import re
import os
import html
import glob
import json
from concurrent.futures import ThreadPoolExecutor, as_completed


def extract_raw_html(html_path):
    """
    预处理：从带行号查看器的HTML包装文件中提取原始HTML源码。
    如果文件不是包装格式（无line-content），则直接返回原内容。
    """
    with open(html_path, 'r', encoding='utf-8') as f:
        content = f.read()

    # 检测是否为包装格式（含 line-content 的td）
    if 'line-content' not in content:
        return content  # 已是纯HTML，直接返回

    # 提取所有 line-content 单元格内容
    lines = re.findall(r'<td class="line-content">(.*?)</td>', content, re.DOTALL)

    raw_lines = []
    for line in lines:
        # 去除语法高亮的 <span> 标签
        stripped = re.sub(r'<span[^>]*>', '', line)
        stripped = re.sub(r'</span>', '', stripped)
        # 解码HTML实体：&lt; → < , &gt; → > , &quot; → " 等
        stripped = html.unescape(stripped)
        raw_lines.append(stripped)

    return '\n'.join(raw_lines)


def extract_questions_from_content(content):
    """
    核心提取逻辑：从原始HTML内容中提取客观题（单选、多选、判断）。
    返回 question_data 字典，提取失败返回 None。
    """
    # 1. 按题型标题分割内容
    type_pattern = r'<h2[^>]*class="[^"]*type_tit[^"]*"[^>]*>([^<]+)</h2>'
    type_matches = list(re.finditer(type_pattern, content, re.DOTALL))
    if not type_matches:
        return None

    # 存储每个题型区域
    sections = []
    for i, m in enumerate(type_matches):
        type_name = m.group(1).strip()
        start = m.end()
        end = type_matches[i + 1].start() if i + 1 < len(type_matches) else len(content)
        section_html = content[start:end]
        sections.append((type_name, section_html))

    # 结果容器
    question_data = {
        '单选题': [],
        '多选题': [],
        '判断题': []
    }

    # 2. 在每个题型区域内提取题目
    for type_name, section in sections:
        if '单选题' in type_name:
            q_type = '单选题'
        elif '多选题' in type_name:
            q_type = '多选题'
        elif '判断题' in type_name:
            q_type = '判断题'
        else:
            continue

        h3_pattern = r'<h3[^>]*class="[^"]*mark_name[^"]*"[^>]*>(.*?)</h3>'
        h3_matches = list(re.finditer(h3_pattern, section, re.DOTALL))

        for h3_match in h3_matches:
            h3_content = h3_match.group(1)

            num_match = re.search(r'(\d+)\.', h3_content)
            number = num_match.group(1) if num_match else '?'

            stem_match = re.search(
                r'<span[^>]*class="[^"]*qtContent[^"]*"[^>]*>(.*?)</span>',
                h3_content, re.DOTALL
            )
            stem = stem_match.group(1).strip() if stem_match else ''

            start_pos = h3_match.end()
            next_h3 = re.search(h3_pattern, section[start_pos:], re.DOTALL)
            end_pos = start_pos + next_h3.start() if next_h3 else len(section)
            body = section[start_pos:end_pos]

            ul_match = re.search(
                r'<ul[^>]*class="[^"]*mark_letter[^"]*"[^>]*>(.*?)</ul>',
                body, re.DOTALL
            )
            options = []
            if ul_match:
                ul_content = ul_match.group(1)
                li_matches = re.findall(r'<li[^>]*>(.*?)</li>', ul_content, re.DOTALL)
                for li in li_matches:
                    opt_text = re.sub(r'<[^>]+>', '', li).strip()
                    if opt_text:
                        options.append(opt_text)
            else:
                li_matches = re.findall(r'<li[^>]*>(.*?)</li>', body, re.DOTALL)
                for li in li_matches:
                    opt_text = re.sub(r'<[^>]+>', '', li).strip()
                    if opt_text:
                        options.append(opt_text)

            right_match = re.search(
                r'<span[^>]*class="[^"]*rightAnswerContent[^"]*"[^>]*>(.*?)</span>',
                body, re.DOTALL
            )
            correct = right_match.group(1).strip() if right_match else ''

            question_data[q_type].append({
                'number': number,
                'stem': stem,
                'options': options,
                'correct': correct
            })

    return question_data


def parse_single_exam(html_path):
    """
    解析单个HTML文件，返回带源文件标记的完整结果。
    返回: dict { 'source': 文件名, 'status': 'ok'|'error', 'data': {...}, 'error': 错误信息 }
    """
    filename = os.path.basename(html_path)
    result = {
        'source': filename,
        'status': 'error',
        'data': None,
        'error': None
    }

    try:
        content = extract_raw_html(html_path)
        question_data = extract_questions_from_content(content)

        if question_data is None:
            result['error'] = '未找到题型标题，请检查 HTML 文件是否完整。'
            return result

        total = sum(len(v) for v in question_data.values())
        if total == 0:
            result['error'] = '未提取到任何题目，请检查 HTML 结构是否与预期一致。'
            return result

        result['status'] = 'ok'
        result['data'] = question_data

        # 单文件日志
        print(f"  [{filename}] 提取到 {total} 道客观题"
              f"（单选:{len(question_data['单选题'])}"
              f" 多选:{len(question_data['多选题'])}"
              f" 判断:{len(question_data['判断题'])}）")

    except Exception as e:
        result['error'] = str(e)
        print(f"  [{filename}] 解析异常: {e}")

    return result


def batch_parse(html_paths, max_workers=4):
    """
    批量解析多个HTML文件（并发处理）。
    参数:
        html_paths: HTML文件路径列表
        max_workers: 最大并发线程数
    返回:
        results: 解析结果列表，每项包含 source + data
    """
    results = []

    with ThreadPoolExecutor(max_workers=max_workers) as executor:
        future_map = {
            executor.submit(parse_single_exam, path): path
            for path in html_paths
        }
        for future in as_completed(future_map):
            results.append(future.result())

    # 按文件名排序以保证输出顺序稳定
    results.sort(key=lambda r: r['source'])
    return results


def discover_html_files(target_dir='.', pattern='*.html'):
    """
    自动发现目录下所有HTML文件。
    参数:
        target_dir: 目标目录
        pattern: 文件匹配模式（支持 glob）
    返回: 文件绝对路径列表
    """
    search_pattern = os.path.join(target_dir, pattern)
    return sorted(glob.glob(search_pattern))


def write_single_txt(result, output_dir='.'):
    """为一个文件的解析结果生成独立TXT文件。"""
    filename = result['source']
    base_name = os.path.splitext(filename)[0]
    output_path = os.path.join(output_dir, f'{base_name}_answers.txt')

    with open(output_path, 'w', encoding='utf-8') as f:
        f.write(f"来源文件：{filename}\n")
        for q_type in ['单选题', '多选题', '判断题']:
            items = result['data'].get(q_type, [])
            if not items:
                continue
            f.write(f"\n{'=' * 10} {q_type}（共 {len(items)} 题）{'=' * 10}\n\n")
            for item in items:
                f.write(f"{item['number']}. {item['stem']}\n")
                if item['options']:
                    for opt in item['options']:
                        f.write(f"   {opt}\n")
                f.write(f"   正确答案：{item['correct']}\n\n")

    return output_path


def write_batch_summary(results, output_dir='.'):
    """生成批量处理汇总报告（TXT）。"""
    output_path = os.path.join(output_dir, 'batch_summary.txt')

    ok_results = [r for r in results if r['status'] == 'ok']
    err_results = [r for r in results if r['status'] != 'ok']

    total_all = sum(
        sum(len(v) for v in r['data'].values())
        for r in ok_results
    )

    with open(output_path, 'w', encoding='utf-8') as f:
        f.write("=" * 50 + "\n")
        f.write("        超星考试客观题 批量爬取汇总报告\n")
        f.write("=" * 50 + "\n\n")
        f.write(f"处理文件总数: {len(results)}\n")
        f.write(f"成功: {len(ok_results)}  失败: {len(err_results)}\n")
        f.write(f"提取客观题总数: {total_all} 道\n\n")

        if ok_results:
            f.write("-" * 50 + "\n")
            f.write(f"{'文件名':<30} {'单选':>5} {'多选':>5} {'判断':>5} {'合计':>5}\n")
            f.write("-" * 50 + "\n")
            for r in ok_results:
                d = r['data']
                sc = len(d.get('单选题', []))
                mc = len(d.get('多选题', []))
                tf = len(d.get('判断题', []))
                f.write(f"{r['source']:<30} {sc:>5} {mc:>5} {tf:>5} {sc + mc + tf:>5}\n")
            f.write("-" * 50 + "\n\n")

            # 按文件列出题目明细（精简版：仅题号与答案）
            f.write("=" * 50 + "\n")
            f.write("  答案速查表\n")
            f.write("=" * 50 + "\n\n")
            for r in ok_results:
                f.write(f"【{r['source']}】\n")
                for q_type in ['单选题', '多选题', '判断题']:
                    items = r['data'].get(q_type, [])
                    if not items:
                        continue
                    answers = '  '.join(
                        f"{it['number']}.{it['correct']}" for it in items
                    )
                    f.write(f"  {q_type}: {answers}\n")
                f.write("\n")

        if err_results:
            f.write("=" * 50 + "\n")
            f.write("  失败文件\n")
            f.write("=" * 50 + "\n\n")
            for r in err_results:
                f.write(f"  [{r['source']}] {r['error']}\n")

    return output_path


def write_batch_json(results, output_dir='.'):
    """
    将所有解析结果统一输出为结构化JSON文件。
    便于后续程序化查阅和数据处理。
    """
    output_path = os.path.join(output_dir, 'batch_results.json')

    export = []
    for r in results:
        record = {
            'source_file': r['source'],
            'status': r['status'],
            'error': r['error'],
            'questions': {}
        }
        if r['status'] == 'ok' and r['data']:
            for q_type in ['单选题', '多选题', '判断题']:
                items = r['data'].get(q_type, [])
                if items:
                    record['questions'][q_type] = items

        export.append(record)

    with open(output_path, 'w', encoding='utf-8') as f:
        json.dump(export, f, ensure_ascii=False, indent=2)

    return output_path


def batch_run(html_paths, output_dir='.', max_workers=4,
              single_txt=True, summary_txt=True, summary_json=True):
    """
    一站式批量处理入口：发现文件 → 并发解析 → 统一输出。

    参数:
        html_paths: HTML文件路径列表
        output_dir: 输出目录
        max_workers: 并发线程数
        single_txt: 是否为每个文件单独生成TXT
        summary_txt: 是否生成汇总TXT
        summary_json: 是否生成汇总JSON
    """
    if not html_paths:
        print("错误：未找到任何HTML文件。")
        return

    print(f"\n共发现 {len(html_paths)} 个HTML文件，开始批量解析（并发数: {max_workers}）...\n")

    os.makedirs(output_dir, exist_ok=True)
    results = batch_parse(html_paths, max_workers=max_workers)

    ok_count = sum(1 for r in results if r['status'] == 'ok')
    err_count = len(results) - ok_count
    total_questions = sum(
        sum(len(v) for v in r['data'].values())
        for r in results if r['status'] == 'ok'
    )

    print(f"\n{'=' * 50}")
    print(f"  批量解析完成 — 成功: {ok_count}  失败: {err_count}  总题数: {total_questions}")
    print(f"{'=' * 50}\n")

    # 为每个文件生成独立答案
    if single_txt:
        for r in results:
            if r['status'] == 'ok':
                path = write_single_txt(r, output_dir)
                print(f"  → {path}")

    # 生成汇总报告
    if summary_txt:
        path = write_batch_summary(results, output_dir)
        print(f"\n  → 汇总报告: {path}")

    # 生成结构化JSON
    if summary_json:
        path = write_batch_json(results, output_dir)
        print(f"  → 结构化数据: {path}")

    return results


# ============================================================
#  命令行入口
# ============================================================
if __name__ == '__main__':
    import argparse

    parser = argparse.ArgumentParser(description='超星考试客观题批量爬取工具')
    parser.add_argument(
        'files', nargs='*',
        help='HTML文件路径（可指定多个），不指定则自动发现当前目录下所有 .html 文件'
    )
    parser.add_argument(
        '-d', '--dir', default='.',
        help='HTML文件所在目录（与 files 参数互斥，默认当前目录）'
    )
    parser.add_argument(
        '-p', '--pattern', default='*.html',
        help='文件匹配模式（与 --dir 配合使用，默认 *.html）'
    )
    parser.add_argument(
        '-o', '--output-dir', default='.',
        help='输出目录（默认当前目录）'
    )
    parser.add_argument(
        '-w', '--workers', type=int, default=4,
        help='并发线程数（默认4）'
    )
    parser.add_argument(
        '--no-single', action='store_true',
        help='不生成单文件TXT'
    )
    parser.add_argument(
        '--no-summary', action='store_true',
        help='不生成汇总TXT'
    )
    parser.add_argument(
        '--no-json', action='store_true',
        help='不生成JSON'
    )

    args = parser.parse_args()

    # 确定输入文件列表
    if args.files:
        html_paths = args.files
    else:
        html_paths = discover_html_files(args.dir, args.pattern)

    if not html_paths:
        print(f"未找到任何HTML文件。请检查目录 '{args.dir}' 或指定的文件路径。")
        exit(1)

    batch_run(
        html_paths,
        output_dir=args.output_dir,
        max_workers=args.workers,
        single_txt=not args.no_single,
        summary_txt=not args.no_summary,
        summary_json=not args.no_json
    )