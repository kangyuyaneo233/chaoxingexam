"""
作业页面HTML解析爬虫 — 从超星作业详情页HTML源码中提取
所有题目的题干、题枝（选项）和参考答案，输出为纯净TXT文件。
不包含学生答案、得分、判对错等分析信息。

适用页面：超星学习通 作业详情页
"""

import re
import os
import html as html_mod
import glob
from concurrent.futures import ThreadPoolExecutor, as_completed

# ─── 可识别的客观题类型关键词 ───
OBJECTIVE_TYPES = ['单选题', '多选题', '判断题']

# ─── 可识别的主观题类型关键词 ───
SUBJECTIVE_TYPES = ['简答题', '论述题', '名词解释', '计算题', '填空题', '案例分析题', '材料分析题']


# ============================================================
#  预处理：提取原始HTML
# ============================================================
def extract_raw_html(html_path):
    """
    从带行号查看器的HTML包装文件中提取原始HTML源码。
    如果不是包装格式（无line-content），直接返回原内容。
    """
    with open(html_path, 'r', encoding='utf-8') as f:
        content = f.read()

    if 'line-content' not in content:
        return content

    # 提取所有 line-content 单元格内容
    lines = re.findall(r'<td class="line-content">(.*?)</td>', content, re.DOTALL)
    raw_lines = []
    for line in lines:
        stripped = re.sub(r'<span[^>]*>', '', line)
        stripped = re.sub(r'</span>', '', stripped)
        stripped = html_mod.unescape(stripped)
        raw_lines.append(stripped)
    return '\n'.join(raw_lines)


# ============================================================
#  HTML文本清洗工具
# ============================================================
def strip_all_tags(text):
    """
    去除所有HTML标签，保留纯文本。
    <br>/<br/> → 换行符, </p> → 换行符, 其他标签直接剔除。
    压缩多余空行。
    """
    if not text:
        return ''
    text = re.sub(r'<br\s*/?\s*>', '\n', text, flags=re.IGNORECASE)
    text = re.sub(r'</p>', '\n', text, flags=re.IGNORECASE)
    text = re.sub(r'<[^>]+>', '', text)
    text = html_mod.unescape(text)
    # 压缩多余空白行
    text = re.sub(r'\n{3,}', '\n\n', text)
    text = re.sub(r'[\t ]+', ' ', text)
    return text.strip()


def clean_inline_text(text):
    """
    去除HTML标签并合并换行为空格（适合单行文本如选项）。
    """
    if not text:
        return ''
    text = re.sub(r'<br\s*/?\s*>', ' ', text, flags=re.IGNORECASE)
    text = re.sub(r'</p>', ' ', text, flags=re.IGNORECASE)
    text = re.sub(r'<[^>]+>', '', text)
    text = html_mod.unescape(text)
    text = re.sub(r'\s+', ' ', text)
    return text.strip()


# ============================================================
#  题型区域划分
# ============================================================
def split_type_sections(content):
    """
    按 <h2 class="type_tit"> 分割内容为不同题型区域。
    返回 [(type_name_str, section_html), ...]
    """
    type_pattern = r'<h2[^>]*class="[^"]*type_tit[^"]*"[^>]*>(.*?)</h2>'
    type_matches = list(re.finditer(type_pattern, content, re.DOTALL))

    if not type_matches:
        return []

    sections = []
    for i, m in enumerate(type_matches):
        type_name_raw = m.group(1).strip()
        # 标准化题型名称：只保留中文字符（题型关键词）
        type_name_clean = re.sub(r'\s+', '', type_name_raw)
        start = m.end()
        end = type_matches[i + 1].start() if i + 1 < len(type_matches) else len(content)
        sections.append((type_name_raw, type_name_clean, content[start:end]))

    return sections


def classify_question_type(type_name_clean):
    """判断题型属于客观题还是主观题，返回 (category, specific_type)"""
    for t in OBJECTIVE_TYPES:
        if t in type_name_clean:
            return 'objective', t
    for t in SUBJECTIVE_TYPES:
        if t in type_name_clean:
            return 'subjective', t
    return None, None


# ============================================================
#  提取题目容器（每个 div.questionLi，处理嵌套div）
# ============================================================
def extract_question_blocks(section_html):
    """
    在题型区域内提取所有完整的题目div块（含结束标签）。
    返回每个题目的完整HTML字符串列表。

    考虑 div 嵌套，按 <div class="...questionLi..."> 计数匹配 </div>。
    """
    pattern_start = r'<div[^>]*class="[^"]*questionLi[^"]*"[^>]*>'
    blocks = []

    # 找到所有起始位置
    start_matches = list(re.finditer(pattern_start, section_html, re.DOTALL))

    for i, sm in enumerate(start_matches):
        start_idx = sm.start()
        # 从起始标签之后开始找匹配的 </div>
        pos = sm.end()
        depth = 1
        while depth > 0 and pos < len(section_html):
            # 找下一个 <div 或 </div>
            next_open = section_html.find('<div', pos)
            next_close = section_html.find('</div>', pos)

            if next_close == -1:
                break

            if next_open != -1 and next_open < next_close:
                # 遇到嵌套的 <div>，深度+1
                depth += 1
                pos = next_open + 4
            else:
                # 遇到 </div>，深度-1
                depth -= 1
                if depth == 0:
                    end_idx = next_close + len('</div>')
                    break
                pos = next_close + len('</div>')

        if depth == 0:
            blocks.append(section_html[start_idx:end_idx])

    return blocks


# ============================================================
#  客观题解析
# ============================================================
def parse_objective_question(block_html, q_type):
    """
    解析一道客观题（单选/多选/判断）。
    返回题目数据字典，解析失败返回 None。
    """
    try:
        # --- 提取 h3 标签内的题干和题号 ---
        h3_match = re.search(
            r'<h3[^>]*class="[^"]*mark_name[^"]*"[^>]*>(.*?)</h3>',
            block_html, re.DOTALL
        )
        if not h3_match:
            return None
        h3_content = h3_match.group(1)

        num_match = re.search(r'(\d+)\.', h3_content)
        number = num_match.group(1) if num_match else '?'

        stem_match = re.search(
            r'<span[^>]*class="[^"]*qtContent[^"]*"[^>]*>(.*?)</span>',
            h3_content, re.DOTALL
        )
        stem = clean_inline_text(stem_match.group(1)) if stem_match else ''

        # --- 选项 ---
        options = []
        ul_match = re.search(
            r'<ul[^>]*class="[^"]*mark_letter[^"]*"[^>]*>(.*?)</ul>',
            block_html, re.DOTALL
        )
        if ul_match:
            ul_content = ul_match.group(1)
            li_matches = re.findall(r'<li[^>]*>(.*?)</li>', ul_content, re.DOTALL)
            for li in li_matches:
                opt_text = clean_inline_text(li)
                if opt_text:
                    options.append(opt_text)

        # --- 答案区域 ---
        answer_div_match = re.search(
            r'<div[^>]*class="[^"]*mark_answer[^"]*"[^>]*>(.*?)</div>\s*(?=<!--显示知识点|$|</div>)',
            block_html, re.DOTALL
        )
        answer_html = answer_div_match.group(1) if answer_div_match else block_html

        # --- 正确答案 ---
        correct_answer = ''
        correct_match = re.search(
            r'<span[^>]*class="[^"]*rightAnswerContent[^"]*"[^>]*>(.*?)</span>',
            answer_html, re.DOTALL
        )
        if correct_match:
            correct_answer = clean_inline_text(correct_match.group(1))

        # element-invisible-hidden 备选提取
        if not correct_answer:
            invisible_match = re.search(
                r'<span[^>]*class="[^"]*element-invisible-hidden[^"]*"[^>]*>\s*:?(.*?)\s*;\s*</span>',
                answer_html, re.DOTALL
            )
            if invisible_match:
                correct_answer = invisible_match.group(1).strip()

        return {
            'number': int(number) if number.isdigit() else number,
            'question_type': q_type,
            'stem': stem,
            'options': options,
            'correct_answer': correct_answer
        }

    except Exception:
        return None


# ============================================================
#  主观题解析
# ============================================================
def parse_subjective_question(block_html, q_type):
    """
    解析一道主观题（简答/论述/名词解释/计算题等）。
    仅返回题干和参考答案，不含学生答案、得分等分析信息。
    """
    try:
        h3_match = re.search(
            r'<h3[^>]*class="[^"]*mark_name[^"]*"[^>]*>(.*?)</h3>',
            block_html, re.DOTALL
        )
        if not h3_match:
            return None
        h3_content = h3_match.group(1)

        num_match = re.search(r'(\d+)\.', h3_content)
        number = num_match.group(1) if num_match else '?'

        stem_match = re.search(
            r'<span[^>]*class="[^"]*qtContent[^"]*"[^>]*>(.*?)</span>',
            h3_content, re.DOTALL
        )
        stem = clean_inline_text(stem_match.group(1)) if stem_match else ''

        # 参考答案：dd.rightAnswerContent（作业页） 或 span.rightAnswerContent（考试页）
        correct_answer = ''
        correct_dd_match = re.search(
            r'<dd[^>]*class="[^"]*rightAnswerContent[^"]*"[^>]*>(.*?)</dd>',
            block_html, re.DOTALL
        )
        if correct_dd_match:
            correct_answer = strip_all_tags(correct_dd_match.group(1))

        if not correct_answer:
            correct_span_match = re.search(
                r'<span[^>]*class="[^"]*rightAnswerContent[^"]*"[^>]*>(.*?)</span>',
                block_html, re.DOTALL
            )
            if correct_span_match:
                correct_answer = clean_inline_text(correct_span_match.group(1))

        return {
            'number': int(number) if number.isdigit() else number,
            'question_type': q_type,
            'stem': stem,
            'options': [],
            'correct_answer': correct_answer
        }

    except Exception:
        return None


# ============================================================
#  单页面解析
# ============================================================
def parse_homework_html(html_path):
    """
    解析单个作业HTML文件，统一提取客观题+主观题。
    返回:
        {
            'source': 文件名,
            'title': 作业标题,
            'status': 'ok' | 'partial' | 'error',
            'questions': [...],
            'statistics': {'total': N, 'objective': N, 'subjective': N, ...},
            'errors': [...]
        }
    """
    filename = os.path.basename(html_path)
    result = {
        'source': filename,
        'title': '',
        'status': 'error',
        'questions': [],
        'statistics': {},
        'errors': []
    }

    try:
        content = extract_raw_html(html_path)

        # --- 提取作业标题 ---
        title_match = re.search(
            r'<h2[^>]*class="[^"]*mark_title[^"]*"[^>]*>(.*?)</h2>',
            content, re.DOTALL
        )
        if title_match:
            result['title'] = clean_inline_text(title_match.group(1))

        # --- 按题型分割 ---
        sections = split_type_sections(content)
        if not sections:
            result['errors'].append('未找到题型标题（h2.type_tit），请确认HTML是作业详情页。')
            return result

        all_questions = []
        for type_raw, type_clean, section_html in sections:
            category, q_type = classify_question_type(type_clean)
            if category is None:
                result['errors'].append(f'无法识别的题型: {type_raw.strip()}')
                continue

            # 提取该题型区域内的所有题目块
            blocks = extract_question_blocks(section_html)
            if not blocks:
                # 尝试降级：直接在整个section中按questionLi匹配（无嵌套版）
                blocks_simple = re.findall(
                    r'<div[^>]*class="[^"]*questionLi[^"]*"[^>]*>.*?</div>\s*(?=<div[^>]*class="[^"]*questionLi|</div>\s*</div>\s*$|<!--|$)',
                    section_html, re.DOTALL
                )
                # 如果也没匹配到，用更简单的方法：按 questionLi 起始标签分割
                if not blocks_simple:
                    question_starts = list(re.finditer(
                        r'<div[^>]*class="[^"]*questionLi[^"]*"[^>]*>',
                        section_html, re.DOTALL
                    ))
                    blocks_simple = []
                    for i, qs in enumerate(question_starts):
                        start = qs.start()
                        end = question_starts[i + 1].start() if i + 1 < len(question_starts) else len(section_html)
                        blocks_simple.append(section_html[start:end])
                blocks = blocks_simple

            for block in blocks:
                if category == 'objective':
                    q_data = parse_objective_question(block, q_type)
                else:
                    q_data = parse_subjective_question(block, q_type)

                if q_data:
                    all_questions.append(q_data)
                else:
                    # 提取失败，记录但跳过
                    num_try = re.search(r'(\d+)\.', block)
                    num_str = num_try.group(1) if num_try else '?'
                    result['errors'].append(
                        f'{q_type} 第{num_str}题解析失败，HTML结构可能异常'
                    )

        result['questions'] = all_questions
        obj_count = sum(1 for q in all_questions if q['question_type'] in OBJECTIVE_TYPES)
        subj_count = sum(1 for q in all_questions if q['question_type'] in SUBJECTIVE_TYPES)

        result['statistics'] = {
            'total': len(all_questions),
            'objective': obj_count,
            'subjective': subj_count,
            'by_type': {}
        }
        for qt in sorted(set(q['question_type'] for q in all_questions)):
            result['statistics']['by_type'][qt] = sum(
                1 for q in all_questions if q['question_type'] == qt
            )

        if len(all_questions) == 0 and result['errors']:
            result['status'] = 'error'
        elif result['errors']:
            result['status'] = 'partial'
        else:
            result['status'] = 'ok'

        # 日志输出
        by_type_str = '  '.join(
            f'{t}:{c}' for t, c in result['statistics']['by_type'].items()
        )
        print(f"  [{filename}] 提取 {len(all_questions)} 道题（{by_type_str}）"
              f"{' [有警告]' if result['errors'] else ''}")

    except Exception as e:
        result['status'] = 'error'
        result['errors'].append(f'解析异常: {str(e)}')
        print(f"  [{filename}] 解析异常: {e}")

    return result


# ============================================================
#  批量处理
# ============================================================
def batch_parse(html_paths, max_workers=4):
    """并发批量解析多个HTML文件。"""
    results = []
    with ThreadPoolExecutor(max_workers=max_workers) as executor:
        future_map = {
            executor.submit(parse_homework_html, path): path
            for path in html_paths
        }
        for future in as_completed(future_map):
            results.append(future.result())
    results.sort(key=lambda r: r['source'])
    return results


def discover_html_files(target_dir='.', pattern='*.html'):
    """自动发现目录下所有HTML文件。"""
    return sorted(glob.glob(os.path.join(target_dir, pattern)))


# ============================================================
#  TXT输出（仅题干+题枝+参考答案）
# ============================================================
def write_questions_txt(results, output_dir='.'):
    """
    生成纯题目+答案TXT文件，每个HTML文件对应一个TXT。
    只包含：题干、选项（客观题）、参考答案。
    不含：学生答案、得分、判对错等分析信息。
    """
    os.makedirs(output_dir, exist_ok=True)

    for r in results:
        if r['status'] not in ('ok', 'partial'):
            continue

        base_name = os.path.splitext(r['source'])[0]
        txt_path = os.path.join(output_dir, f'{base_name}_题目答案.txt')

        with open(txt_path, 'w', encoding='utf-8') as f:
            # 标题
            f.write(f"作业：{r['title']}\n" if r['title'] else '')
            f.write(f"来源：{r['source']}\n")
            f.write("=" * 60 + "\n\n")

            # 按题型分组输出
            type_order = OBJECTIVE_TYPES + SUBJECTIVE_TYPES
            q_by_type = {}
            for q in r['questions']:
                qt = q['question_type']
                if qt not in q_by_type:
                    q_by_type[qt] = []
                q_by_type[qt].append(q)

            for qt in type_order:
                if qt not in q_by_type:
                    continue
                items = q_by_type[qt]
                f.write(f"{'─' * 30}\n")
                f.write(f"  {qt}（共 {len(items)} 题）\n")
                f.write(f"{'─' * 30}\n\n")

                for q in items:
                    f.write(f"{q['number']}. 【{q['question_type']}】{q['stem']}\n")
                    # 客观题：列出所有选项
                    if q['options']:
                        for opt in q['options']:
                            f.write(f"    {opt}\n")
                    # 参考答案
                    f.write(f"    参考答案：{q['correct_answer']}\n")
                    f.write("\n")

            f.write("=" * 60 + "\n")
            f.write(f"  以上共 {len(r['questions'])} 道题\n")

        print(f"  → {txt_path}")


# ============================================================
#  汇总报告（格式与考试爬虫保持一致）
# ============================================================
def write_summary(results, output_dir='.'):
    """
    生成批量处理汇总报告。
    格式与考试爬虫的 batch_summary.txt / subjective_summary.txt 一致。
    """
    os.makedirs(output_dir, exist_ok=True)
    summary_path = os.path.join(output_dir, 'batch_summary.txt')

    ok_results = [r for r in results if r['status'] in ('ok', 'partial')]
    err_results = [r for r in results if r['status'] == 'error']

    total_questions = sum(
        r['statistics'].get('total', 0) for r in ok_results
    )

    # 收集所有出现的题型（按固定顺序排列）
    all_type_names = OBJECTIVE_TYPES + SUBJECTIVE_TYPES
    # 找出实际出现的题型
    actual_types = []
    for t in all_type_names:
        for r in ok_results:
            if t in r['statistics'].get('by_type', {}):
                actual_types.append(t)
                break

    with open(summary_path, 'w', encoding='utf-8') as f:
        f.write("=" * 60 + "\n")
        f.write("        超星作业试题 批量爬取汇总报告\n")
        f.write("=" * 60 + "\n\n")
        f.write(f"处理文件总数: {len(results)}\n")
        f.write(f"成功: {len(ok_results)}  失败: {len(err_results)}\n")
        f.write(f"提取试题总数: {total_questions} 道\n\n")

        # ── 统计表 ──
        if ok_results:
            # 表头: 文件名 + 各题型列 + 合计
            col_width = 28
            type_col_width = 6
            header = f"{'文件名':<{col_width}}"
            for t in actual_types:
                header += f" {t:>{type_col_width}}"
            header += f" {'合计':>{type_col_width}}"
            f.write("-" * 60 + "\n")
            f.write(header + "\n")
            f.write("-" * 60 + "\n")

            for r in ok_results:
                bt = r['statistics'].get('by_type', {})
                row = f"{r['source']:<{col_width}}"
                row_total = 0
                for t in actual_types:
                    cnt = bt.get(t, 0)
                    row += f" {cnt:>{type_col_width}}"
                    row_total += cnt
                row += f" {row_total:>{type_col_width}}"
                f.write(row + "\n")
            f.write("-" * 60 + "\n\n")

            # ── 客观题答案速查表 ──
            has_objective = any(
                r['statistics'].get('objective', 0) > 0 for r in ok_results
            )
            if has_objective:
                f.write("=" * 60 + "\n")
                f.write("  答案速查表\n")
                f.write("=" * 60 + "\n\n")
                for r in ok_results:
                    f.write(f"【{r['source']}】\n")
                    for qt in OBJECTIVE_TYPES:
                        items = [q for q in r['questions'] if q['question_type'] == qt]
                        if not items:
                            continue
                        answers = '  '.join(
                            f"{it['number']}.{it['correct_answer']}" for it in items
                        )
                        f.write(f"  {qt}: {answers}\n")
                    f.write("\n")

            # ── 主观题一览 ──
            has_subjective = any(
                r['statistics'].get('subjective', 0) > 0 for r in ok_results
            )
            if has_subjective:
                f.write("=" * 60 + "\n")
                f.write("  主观题一览\n")
                f.write("=" * 60 + "\n\n")
                for r in ok_results:
                    subj_items = [q for q in r['questions'] if q['question_type'] in SUBJECTIVE_TYPES]
                    if not subj_items:
                        continue
                    f.write(f"【{r['source']}】\n")
                    for qt in SUBJECTIVE_TYPES:
                        items = [q for q in subj_items if q['question_type'] == qt]
                        if not items:
                            continue
                        f.write(f"  --- {qt}（共 {len(items)} 题）---\n")
                        for item in items:
                            stem_short = item['stem'][:60] + '...' if len(item['stem']) > 60 else item['stem']
                            f.write(f"    {item['number']}. {stem_short}\n")
                            corr_short = item['correct_answer'][:80] + '...' if len(item['correct_answer']) > 80 else item['correct_answer']
                            f.write(f"       正确答案: {corr_short}\n")
                        f.write("\n")

        # ── 失败文件 ──
        if err_results:
            f.write("=" * 60 + "\n")
            f.write("  失败文件\n")
            f.write("=" * 60 + "\n\n")
            for r in err_results:
                for err in r['errors']:
                    f.write(f"  [{r['source']}] {err}\n")

    print(f"  → 汇总报告: {summary_path}")


# ============================================================
#  一站式批量处理入口
# ============================================================
def batch_run(html_paths, output_dir='.', max_workers=4):
    """一站式批量处理入口：解析 → 输出TXF + 汇总报告。"""
    if not html_paths:
        print("错误：未找到任何HTML文件。")
        return

    print(f"\n共发现 {len(html_paths)} 个HTML文件，"
          f"开始批量解析（并发数: {max_workers}）...\n")

    results = batch_parse(html_paths, max_workers=max_workers)

    ok_count = sum(1 for r in results if r['status'] in ('ok', 'partial'))
    err_count = len(results) - ok_count
    total_q = sum(
        r['statistics'].get('total', 0) for r in results
        if r['status'] in ('ok', 'partial')
    )

    print(f"\n{'=' * 60}")
    print(f"  提取完成 — 成功: {ok_count}  失败: {err_count}  总题数: {total_q}")
    print(f"{'=' * 60}\n")

    write_questions_txt(results, output_dir)
    write_summary(results, output_dir)
    return results


# ============================================================
#  命令行入口
# ============================================================
if __name__ == '__main__':
    import argparse

    parser = argparse.ArgumentParser(description='超星作业试题提取工具 — 输出纯净题干+题枝+参考答案TXT')
    parser.add_argument(
        'files', nargs='*',
        help='HTML文件路径（可指定多个），不指定则自动发现当前目录下所有 .html 文件'
    )
    parser.add_argument(
        '-d', '--dir', default='.',
        help='HTML文件所在目录（默认当前目录）'
    )
    parser.add_argument(
        '-p', '--pattern', default='*.html',
        help='文件匹配模式（默认 *.html）'
    )
    parser.add_argument(
        '-o', '--output-dir', default='.',
        help='输出目录（默认当前目录）'
    )
    parser.add_argument(
        '-w', '--workers', type=int, default=4,
        help='并发线程数（默认4）'
    )

    args = parser.parse_args()

    if args.files:
        html_paths = args.files
    else:
        html_paths = discover_html_files(args.dir, args.pattern)

    if not html_paths:
        print(f"未找到任何HTML文件。请检查目录 '{args.dir}' 或指定的文件路径。")
        exit(1)

    batch_run(html_paths, output_dir=args.output_dir, max_workers=args.workers)
