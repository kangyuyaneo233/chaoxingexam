"""
主观题提取爬虫 — 从超星考试详情HTML中提取简答题、论述题等主观题
的题目、学生答案与正确答案，输出为结构化JSON文件。
"""
import re
import os
import html as html_mod
import json
import glob
from concurrent.futures import ThreadPoolExecutor, as_completed

# ─── 可识别的主观题类型关键词 ───
SUBJECTIVE_TYPES = ['简答题', '论述题', '名词解释', '计算题', '填空题', '案例分析题', '材料分析题']


# ============================================================
#  预处理：提取原始HTML
# ============================================================
def extract_raw_html(html_path):
    """从带行号查看器的HTML包装文件中提取原始HTML源码。"""
    with open(html_path, 'r', encoding='utf-8') as f:
        content = f.read()

    if 'line-content' not in content:
        return content

    lines = re.findall(r'<td class="line-content">(.*?)</td>', content, re.DOTALL)
    raw_lines = []
    for line in lines:
        stripped = re.sub(r'<span[^>]*>', '', line)
        stripped = re.sub(r'</span>', '', stripped)
        stripped = html_mod.unescape(stripped)
        raw_lines.append(stripped)
    return '\n'.join(raw_lines)


# ============================================================
#  核心提取逻辑
# ============================================================
def extract_subjective_questions(content):
    """
    从原始HTML中提取主观题。
    返回: {
        '简答题': [{number, stem, student_answer, correct_answer}, ...],
        '论述题': [...],
        ...
    }
    """
    # 1. 找出所有题型标题（h2.type_tit）
    type_pattern = r'<h2[^>]*class="[^"]*type_tit[^"]*"[^>]*>(.*?)</h2>'
    type_matches = list(re.finditer(type_pattern, content, re.DOTALL))

    if not type_matches:
        return {}

    # 2. 划分区域
    sections = []
    for i, m in enumerate(type_matches):
        type_name_raw = m.group(1).strip()
        # 将换行符制表符合并为空格，便于类型判断
        type_name = re.sub(r'\s+', '', type_name_raw)
        start = m.end()
        end = type_matches[i + 1].start() if i + 1 < len(type_matches) else len(content)
        sections.append((type_name, content[start:end]))

    # 3. 只保留主观题区域
    result = {}
    for type_name, section in sections:
        q_type = None
        for st in SUBJECTIVE_TYPES:
            if st in type_name:
                q_type = st
                break
        if q_type is None:
            continue  # 跳过客观题

        # 初始化该题型列表
        if q_type not in result:
            result[q_type] = []

        # 4. 在该区域内逐个提取题目
        h3_pattern = r'<h3[^>]*class="[^"]*mark_name[^"]*"[^>]*>(.*?)</h3>'
        h3_matches = list(re.finditer(h3_pattern, section, re.DOTALL))

        for h3_match in h3_matches:
            h3_content = h3_match.group(1)

            # 题号
            num_match = re.search(r'(\d+)\.', h3_content)
            number = num_match.group(1) if num_match else '?'

            # 题干
            stem_match = re.search(
                r'<span[^>]*class="[^"]*qtContent[^"]*"[^>]*>(.*?)</span>',
                h3_content, re.DOTALL
            )
            stem = stem_match.group(1).strip() if stem_match else ''

            # 题目body范围（从h3结束到下一个h3或区域结束）
            start_pos = h3_match.end()
            next_h3 = re.search(h3_pattern, section[start_pos:], re.DOTALL)
            end_pos = start_pos + next_h3.start() if next_h3 else len(section)
            body = section[start_pos:end_pos]

            # 提取学生答案（stuAnswerContent 在 <dd> 标签内）
            stu_match = re.search(
                r'<dd[^>]*class="[^"]*stuAnswerContent[^"]*"[^>]*>(.*?)</dd>',
                body, re.DOTALL
            )
            student_answer = ''
            if stu_match:
                # 保留部分格式标签（<br>, <p>），去除其他标签
                raw_ans = stu_match.group(1).strip()
                student_answer = clean_html_tags(raw_ans)

            # 提取正确答案（rightAnswerContent 在 <dd> 标签内，主观题与客观题不同！）
            correct_match = re.search(
                r'<dd[^>]*class="[^"]*rightAnswerContent[^"]*"[^>]*>(.*?)</dd>',
                body, re.DOTALL
            )
            correct_answer = ''
            if correct_match:
                raw_ans = correct_match.group(1).strip()
                correct_answer = clean_html_tags(raw_ans)

            result[q_type].append({
                'number': number,
                'stem': stem,
                'student_answer': student_answer,
                'correct_answer': correct_answer
            })

    return result


def clean_html_tags(text):
    """
    清理HTML标签，保留文本内容。
    <br> → 换行, <p> → 段落分隔, 其他标签直接去除。
    """
    # 先将 <br> 和 <br/> 等换为换行符
    text = re.sub(r'<br\s*/?\s*>', '\n', text, flags=re.IGNORECASE)
    # 将 </p> 换为换行
    text = re.sub(r'</p>', '\n', text, flags=re.IGNORECASE)
    # 去除剩余所有标签
    text = re.sub(r'<[^>]+>', '', text)
    # 压缩多余空白行
    text = re.sub(r'\n{3,}', '\n\n', text)
    return text.strip()


# ============================================================
#  单文件解析
# ============================================================
def parse_single_file(html_path):
    """解析单个HTML文件中的主观题，返回带源文件标记的结果。"""
    filename = os.path.basename(html_path)
    result = {
        'source': filename,
        'status': 'error',
        'data': None,
        'error': None
    }

    try:
        content = extract_raw_html(html_path)
        question_data = extract_subjective_questions(content)

        total = sum(len(v) for v in question_data.values())
        if total == 0:
            result['error'] = '未找到主观题。'
            return result

        result['status'] = 'ok'
        result['data'] = question_data

        # 日志
        type_summary = '  '.join(
            f'{t}:{len(items)}' for t, items in question_data.items()
        )
        print(f"  [{filename}] 提取到 {total} 道主观题（{type_summary}）")

    except Exception as e:
        result['error'] = str(e)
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
            executor.submit(parse_single_file, path): path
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
#  输出
# ============================================================
def write_output(results, output_dir='.'):
    """
    生成三个输出文件：
    1) subjective_results.json  — 完整结构化JSON
    2) subjective_summary.txt   — 可读汇总报告
    3) {文件名}_主观题.txt      — 每个文件的独立明细
    """
    os.makedirs(output_dir, exist_ok=True)

    # ── JSON 输出 ──
    json_path = os.path.join(output_dir, 'subjective_results.json')
    export = []
    for r in results:
        record = {
            'source_file': r['source'],
            'status': r['status'],
            'error': r['error'],
            'questions': r['data'] if r['status'] == 'ok' else {}
        }
        export.append(record)

    with open(json_path, 'w', encoding='utf-8') as f:
        json.dump(export, f, ensure_ascii=False, indent=2)
    print(f"  → JSON数据: {json_path}")

    # ── 汇总报告 ──
    summary_path = os.path.join(output_dir, 'subjective_summary.txt')
    ok_results = [r for r in results if r['status'] == 'ok']
    err_results = [r for r in results if r['status'] != 'ok']

    with open(summary_path, 'w', encoding='utf-8') as f:
        f.write("=" * 60 + "\n")
        f.write("        超星考试主观题 批量爬取汇总报告\n")
        f.write("=" * 60 + "\n\n")

        total_q = sum(
            sum(len(v) for v in r['data'].values())
            for r in ok_results
        )
        f.write(f"处理文件总数: {len(results)}\n")
        f.write(f"成功: {len(ok_results)}  失败: {len(err_results)}\n")
        f.write(f"提取主观题总数: {total_q} 道\n\n")

        # 统计各类型分布
        type_counts = {}
        for r in ok_results:
            for q_type, items in r['data'].items():
                type_counts[q_type] = type_counts.get(q_type, 0) + len(items)
        if type_counts:
            f.write("各题型分布:\n")
            for t, c in sorted(type_counts.items()):
                f.write(f"  {t}: {c} 道\n")
            f.write("\n")

        if ok_results:
            f.write("-" * 60 + "\n")
            f.write(f"{'文件名':<30} {'主观题数':>8}\n")
            f.write("-" * 60 + "\n")
            for r in ok_results:
                total = sum(len(v) for v in r['data'].values())
                f.write(f"{r['source']:<30} {total:>8}\n")
            f.write("-" * 60 + "\n\n")

            # 按文件逐题列出（精简版：题号 + 题干摘要）
            f.write("=" * 60 + "\n")
            f.write("  主观题一览\n")
            f.write("=" * 60 + "\n\n")
            for r in ok_results:
                f.write(f"【{r['source']}】\n")
                for q_type in ['简答题', '论述题', '名词解释', '计算题', '填空题', '案例分析题', '材料分析题']:
                    items = r['data'].get(q_type, [])
                    if not items:
                        continue
                    f.write(f"  --- {q_type}（共 {len(items)} 题）---\n")
                    for item in items:
                        stem_short = item['stem'][:60] + '...' if len(item['stem']) > 60 else item['stem']
                        f.write(f"    {item['number']}. {stem_short}\n")
                        correct_short = item['correct_answer'][:80] + '...' if len(item['correct_answer']) > 80 else item['correct_answer']
                        f.write(f"       正确答案: {correct_short}\n")
                    f.write("\n")

        if err_results:
            f.write("=" * 60 + "\n")
            f.write("  失败文件\n")
            f.write("=" * 60 + "\n\n")
            for r in err_results:
                f.write(f"  [{r['source']}] {r['error']}\n")

    print(f"  → 汇总报告: {summary_path}")

    # ── 每个文件独立TXT ──
    for r in ok_results:
        base_name = os.path.splitext(r['source'])[0]
        txt_path = os.path.join(output_dir, f'{base_name}_主观题.txt')

        with open(txt_path, 'w', encoding='utf-8') as f:
            f.write(f"来源文件：{r['source']}\n")
            for q_type in ['简答题', '论述题', '名词解释', '计算题', '填空题', '案例分析题', '材料分析题']:
                items = r['data'].get(q_type, [])
                if not items:
                    continue
                f.write(f"\n{'=' * 20} {q_type}（共 {len(items)} 题）{'=' * 20}\n\n")
                for item in items:
                    f.write(f"{item['number']}. {item['stem']}\n\n")
                    if item['student_answer']:
                        f.write(f"  【学生答案】\n  {item['student_answer']}\n\n")
                    f.write(f"  【正确答案】\n  {item['correct_answer']}\n")
                    f.write(f"\n{'-' * 50}\n\n")

        print(f"  → {txt_path}")


def batch_run(html_paths, output_dir='.', max_workers=4):
    """一站式批量处理入口。"""
    if not html_paths:
        print("错误：未找到任何HTML文件。")
        return

    print(f"\n共发现 {len(html_paths)} 个HTML文件，"
          f"开始提取主观题（并发数: {max_workers}）...\n")

    results = batch_parse(html_paths, max_workers=max_workers)

    ok_count = sum(1 for r in results if r['status'] == 'ok')
    err_count = len(results) - ok_count
    total_q = sum(
        sum(len(v) for v in r['data'].values())
        for r in results if r['status'] == 'ok'
    )

    print(f"\n{'=' * 60}")
    print(f"  主观题提取完成 — 成功: {ok_count}  失败: {err_count}  总题数: {total_q}")
    print(f"{'=' * 60}\n")

    write_output(results, output_dir)
    return results


# ============================================================
#  命令行入口
# ============================================================
if __name__ == '__main__':
    import argparse

    parser = argparse.ArgumentParser(description='超星考试主观题批量爬取工具')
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
