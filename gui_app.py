"""
超星试题提取工具 — 统一GUI控制台 (v3.0)
========================================
自动识别作业HTML与考试HTML，支持勾选/搜索/批量提取，
生成结构化汇总报告输出至指定目录。

依赖: Python标准库 (tkinter, re, os, html, json, glob, threading, queue)
"""

import tkinter as tk
from tkinter import ttk, filedialog, messagebox
import os
import re
import html as html_mod
import json
import threading
import queue
import time
from datetime import datetime
from concurrent.futures import ThreadPoolExecutor, as_completed

# ─── 题型常量 ───
OBJECTIVE_TYPES = ['单选题', '多选题', '判断题']
SUBJECTIVE_TYPES = ['简答题', '论述题', '名词解释', '计算题', '填空题', '案例分析题', '材料分析题']

# ─── 默认输出目录（兜底方案）───
APP_DIR = os.path.dirname(os.path.abspath(__file__))
DEFAULT_OUTPUT_DIR = os.path.join(APP_DIR, 'output')
CONFIG_FILE = os.path.join(APP_DIR, 'config.json')


# ============================================================
#  配置文件读写
# ============================================================
def load_config():
    """读取配置文件，返回配置字典。文件不存在或损坏则返回默认配置。"""
    defaults = {
        'output_dir': DEFAULT_OUTPUT_DIR,
        'input_dir': APP_DIR,
        'output_mode': 'per_file'  # 'per_file' 按文件输出 | 'single_file' 合并为单文件
    }
    try:
        if os.path.exists(CONFIG_FILE):
            with open(CONFIG_FILE, 'r', encoding='utf-8') as f:
                cfg = json.load(f)
            # 合并默认值，防止配置文件缺少字段
            for k, v in defaults.items():
                if k not in cfg:
                    cfg[k] = v
            return cfg
    except (json.JSONDecodeError, IOError):
        pass
    return defaults


def save_config(cfg):
    """保存配置到文件。"""
    try:
        with open(CONFIG_FILE, 'w', encoding='utf-8') as f:
            json.dump(cfg, f, ensure_ascii=False, indent=2)
    except IOError as e:
        print(f"警告：无法保存配置文件: {e}")


def validate_output_dir(path):
    """
    校验并确保输出目录可用。
    - 若目录不存在则自动创建
    - 若创建失败或无写入权限则抛出异常
    返回: 绝对路径
    """
    abs_path = os.path.abspath(path)
    try:
        if not os.path.exists(abs_path):
            os.makedirs(abs_path, exist_ok=True)
    except OSError as e:
        raise OSError(f"无法创建输出目录 '{abs_path}': {e}") from e
    if not os.access(abs_path, os.W_OK):
        raise PermissionError(f"目录无写入权限: {abs_path}")
    return abs_path


# ============================================================
#  HTML类型检测
# ============================================================
def detect_html_type(extracted_html, saved_url=''):
    """
    检测HTML页面类型。
    参数:
        extracted_html: 经过extract_raw_html解包后的原始HTML字符串
        saved_url: 页面原始来源URL（从 <!-- saved from url=... --> 中提取），可选
    返回: 'homework' | 'exam'

    作业页面与考试页面的核心区别：
    - 作业页面：题目包裹在 <div class="...questionLi..."> 容器中
    - 考试页面：题目直接按 h3 排列，无 questionLi 容器
    """
    # 1. 检查 <title> 标签中的关键词（最可靠的信号）
    title_match = re.search(r'<title>(.*?)</title>', extracted_html, re.DOTALL)
    if title_match:
        title = title_match.group(1)
        if '作业' in title:
            return 'homework'
        if '考试' in title:
            return 'exam'

    # 2. 来源URL判断（次可靠信号，必须在questionLi之前）
    #    exam-ans/exam → 考试, mooc-ans/work → 作业
    if saved_url:
        if '/exam-ans/' in saved_url or '/exam/' in saved_url:
            return 'exam'
        if '/work/' in saved_url:
            return 'homework'

    # 3. questionLi div 容器（弱信号，仅在没有URL信息时使用）
    if re.search(r'<div[^>]*class="[^"]*questionLi[^"]*"', extracted_html):
        return 'homework'

    # 4. 默认当作考试页面
    return 'exam'


def _extract_saved_url_from_raw(raw_content):
    """从原始文件内容中提取 saved from url 注释中的URL。"""
    m = re.search(r'<!--\s*saved from url.*?(https?://[^\s>]+)', raw_content)
    return m.group(1) if m else ''


def detect_html_type_from_file(html_path):
    """从文件路径检测HTML类型。先读取原始文件获取URL线索，再解包检测结构。"""
    try:
        # 先读取原始文件（前50KB足够），提取 saved-from URL
        saved_url = ''
        with open(html_path, 'r', encoding='utf-8') as f:
            raw_head = f.read(50 * 1024)
        saved_url = _extract_saved_url_from_raw(raw_head)

        # 再提取解包后的HTML
        extracted = extract_raw_html(html_path)
        return detect_html_type(extracted, saved_url)
    except Exception:
        return 'unknown'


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
#  HTML文本清洗工具
# ============================================================
def strip_all_tags(text):
    if not text:
        return ''
    text = re.sub(r'<br\s*/?\s*>', '\n', text, flags=re.IGNORECASE)
    text = re.sub(r'</p>', '\n', text, flags=re.IGNORECASE)
    text = re.sub(r'<[^>]+>', '', text)
    text = html_mod.unescape(text)
    text = re.sub(r'\n{3,}', '\n\n', text)
    text = re.sub(r'[\t ]+', ' ', text)
    return text.strip()


def clean_inline_text(text):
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
    type_pattern = r'<h2[^>]*class="[^"]*type_tit[^"]*"[^>]*>(.*?)</h2>'
    type_matches = list(re.finditer(type_pattern, content, re.DOTALL))
    if not type_matches:
        return []
    sections = []
    for i, m in enumerate(type_matches):
        type_name_raw = m.group(1).strip()
        type_name_clean = re.sub(r'\s+', '', type_name_raw)
        start = m.end()
        end = type_matches[i + 1].start() if i + 1 < len(type_matches) else len(content)
        sections.append((type_name_raw, type_name_clean, content[start:end]))
    return sections


def classify_question_type(type_name_clean):
    for t in OBJECTIVE_TYPES:
        if t in type_name_clean:
            return 'objective', t
    for t in SUBJECTIVE_TYPES:
        if t in type_name_clean:
            return 'subjective', t
    return None, None


# ============================================================
#  ── 作业页面解析（homework_crawler逻辑）──
# ============================================================
def extract_question_blocks(section_html):
    """在题型区域内提取所有完整的题目div块。"""
    pattern_start = r'<div[^>]*class="[^"]*questionLi[^"]*"[^>]*>'
    blocks = []
    start_matches = list(re.finditer(pattern_start, section_html, re.DOTALL))
    for i, sm in enumerate(start_matches):
        start_idx = sm.start()
        pos = sm.end()
        depth = 1
        while depth > 0 and pos < len(section_html):
            next_open = section_html.find('<div', pos)
            next_close = section_html.find('</div>', pos)
            if next_close == -1:
                break
            if next_open != -1 and next_open < next_close:
                depth += 1
                pos = next_open + 4
            else:
                depth -= 1
                if depth == 0:
                    end_idx = next_close + len('</div>')
                    break
                pos = next_close + len('</div>')
        if depth == 0:
            blocks.append(section_html[start_idx:end_idx])
    return blocks


def parse_homework_objective_question(block_html, q_type):
    """作业页面客观题解析。"""
    try:
        h3_match = re.search(
            r'<h3[^>]*class="[^"]*mark_name[^"]*"[^>]*>(.*?)</h3>',
            block_html, re.DOTALL
        )
        if not h3_match:
            return None
        h3_content = h3_match.group(1)
        num_match = re.search(r'(\d+)\.', h3_content)
        number = int(num_match.group(1)) if num_match else '?'

        stem_match = re.search(
            r'<span[^>]*class="[^"]*qtContent[^"]*"[^>]*>(.*?)</span>',
            h3_content, re.DOTALL
        )
        stem = clean_inline_text(stem_match.group(1)) if stem_match else ''

        options = []
        ul_match = re.search(
            r'<ul[^>]*class="[^"]*mark_letter[^"]*"[^>]*>(.*?)</ul>',
            block_html, re.DOTALL
        )
        if ul_match:
            for li in re.findall(r'<li[^>]*>(.*?)</li>', ul_match.group(1), re.DOTALL):
                opt_text = clean_inline_text(li)
                if opt_text:
                    options.append(opt_text)

        answer_div_match = re.search(
            r'<div[^>]*class="[^"]*mark_answer[^"]*"[^>]*>(.*?)</div>\s*(?=<!--|$|</div>)',
            block_html, re.DOTALL
        )
        answer_html = answer_div_match.group(1) if answer_div_match else block_html

        correct_answer = ''
        correct_match = re.search(
            r'<span[^>]*class="[^"]*rightAnswerContent[^"]*"[^>]*>(.*?)</span>',
            answer_html, re.DOTALL
        )
        if correct_match:
            correct_answer = clean_inline_text(correct_match.group(1))
        if not correct_answer:
            inv = re.search(
                r'<span[^>]*class="[^"]*element-invisible-hidden[^"]*"[^>]*>\s*:?(.*?)\s*;\s*</span>',
                answer_html, re.DOTALL
            )
            if inv:
                correct_answer = inv.group(1).strip()

        return {
            'number': number, 'question_type': q_type,
            'stem': stem, 'options': options, 'correct_answer': correct_answer
        }
    except Exception:
        return None


def parse_homework_subjective_question(block_html, q_type):
    """作业页面主观题解析。"""
    try:
        h3_match = re.search(
            r'<h3[^>]*class="[^"]*mark_name[^"]*"[^>]*>(.*?)</h3>',
            block_html, re.DOTALL
        )
        if not h3_match:
            return None
        h3_content = h3_match.group(1)
        num_match = re.search(r'(\d+)\.', h3_content)
        number = int(num_match.group(1)) if num_match else '?'

        stem_match = re.search(
            r'<span[^>]*class="[^"]*qtContent[^"]*"[^>]*>(.*?)</span>',
            h3_content, re.DOTALL
        )
        stem = clean_inline_text(stem_match.group(1)) if stem_match else ''

        correct_answer = ''
        correct_dd = re.search(
            r'<dd[^>]*class="[^"]*rightAnswerContent[^"]*"[^>]*>(.*?)</dd>',
            block_html, re.DOTALL
        )
        if correct_dd:
            correct_answer = strip_all_tags(correct_dd.group(1))
        if not correct_answer:
            correct_span = re.search(
                r'<span[^>]*class="[^"]*rightAnswerContent[^"]*"[^>]*>(.*?)</span>',
                block_html, re.DOTALL
            )
            if correct_span:
                correct_answer = clean_inline_text(correct_span.group(1))

        return {
            'number': number, 'question_type': q_type,
            'stem': stem, 'options': [], 'correct_answer': correct_answer
        }
    except Exception:
        return None


# ============================================================
#  ── 考试页面解析（exam_answers + subjective_answers逻辑）──
# ============================================================
def parse_exam_objective_from_section(section_html, q_type):
    """考试页面客观题解析：从一个题型区域section中提取。"""
    items = []
    h3_pattern = r'<h3[^>]*class="[^"]*mark_name[^"]*"[^>]*>(.*?)</h3>'
    h3_matches = list(re.finditer(h3_pattern, section_html, re.DOTALL))

    for h3_match in h3_matches:
        h3_content = h3_match.group(1)
        num_match = re.search(r'(\d+)\.', h3_content)
        number = int(num_match.group(1)) if num_match else '?'

        stem_match = re.search(
            r'<span[^>]*class="[^"]*qtContent[^"]*"[^>]*>(.*?)</span>',
            h3_content, re.DOTALL
        )
        stem = clean_inline_text(stem_match.group(1)) if stem_match else ''

        start_pos = h3_match.end()
        next_h3 = re.search(h3_pattern, section_html[start_pos:], re.DOTALL)
        end_pos = start_pos + next_h3.start() if next_h3 else len(section_html)
        body = section_html[start_pos:end_pos]

        options = []
        ul_match = re.search(
            r'<ul[^>]*class="[^"]*mark_letter[^"]*"[^>]*>(.*?)</ul>',
            body, re.DOTALL
        )
        if ul_match:
            for li in re.findall(r'<li[^>]*>(.*?)</li>', ul_match.group(1), re.DOTALL):
                opt_text = re.sub(r'<[^>]+>', '', li).strip()
                if opt_text:
                    options.append(opt_text)

        correct_answer = ''
        correct_match = re.search(
            r'<span[^>]*class="[^"]*rightAnswerContent[^"]*"[^>]*>(.*?)</span>',
            body, re.DOTALL
        )
        if correct_match:
            correct_answer = correct_match.group(1).strip()

        items.append({
            'number': number, 'question_type': q_type,
            'stem': stem, 'options': options, 'correct_answer': correct_answer
        })
    return items


def parse_exam_subjective_from_section(section_html, q_type):
    """考试页面主观题解析。"""
    items = []
    h3_pattern = r'<h3[^>]*class="[^"]*mark_name[^"]*"[^>]*>(.*?)</h3>'
    h3_matches = list(re.finditer(h3_pattern, section_html, re.DOTALL))

    for h3_match in h3_matches:
        h3_content = h3_match.group(1)
        num_match = re.search(r'(\d+)\.', h3_content)
        number = int(num_match.group(1)) if num_match else '?'

        stem_match = re.search(
            r'<span[^>]*class="[^"]*qtContent[^"]*"[^>]*>(.*?)</span>',
            h3_content, re.DOTALL
        )
        stem = clean_inline_text(stem_match.group(1)) if stem_match else ''

        start_pos = h3_match.end()
        next_h3 = re.search(h3_pattern, section_html[start_pos:], re.DOTALL)
        end_pos = start_pos + next_h3.start() if next_h3 else len(section_html)
        body = section_html[start_pos:end_pos]

        correct_answer = ''
        correct_dd = re.search(
            r'<dd[^>]*class="[^"]*rightAnswerContent[^"]*"[^>]*>(.*?)</dd>',
            body, re.DOTALL
        )
        if correct_dd:
            correct_answer = strip_all_tags(correct_dd.group(1))
        if not correct_answer:
            correct_span = re.search(
                r'<span[^>]*class="[^"]*rightAnswerContent[^"]*"[^>]*>(.*?)</span>',
                body, re.DOTALL
            )
            if correct_span:
                correct_answer = clean_inline_text(correct_span.group(1))

        items.append({
            'number': number, 'question_type': q_type,
            'stem': stem, 'options': [], 'correct_answer': correct_answer
        })
    return items


# ============================================================
#  统一解析入口
# ============================================================
def parse_html_file(html_path):
    """
    统一解析入口：自动检测类型 → 分发到对应解析器 → 返回统一结构。
    返回: dict { source, title, page_type, status, questions, statistics, errors }
    """
    filename = os.path.basename(html_path)
    result = {
        'source': filename,
        'title': '',
        'page_type': 'unknown',
        'status': 'error',
        'questions': [],
        'statistics': {},
        'errors': []
    }

    try:
        # 先读取原始文件头部获取 saved URL
        saved_url = ''
        with open(html_path, 'r', encoding='utf-8') as f:
            saved_url = _extract_saved_url_from_raw(f.read(50 * 1024))

        content = extract_raw_html(html_path)
        page_type = detect_html_type(content, saved_url)
        result['page_type'] = page_type

        # 提取标题
        title_match = re.search(
            r'<h2[^>]*class="[^"]*mark_title[^"]*"[^>]*>(.*?)</h2>',
            content, re.DOTALL
        )
        if title_match:
            result['title'] = clean_inline_text(title_match.group(1))

        # 按题型分割
        sections = split_type_sections(content)
        if not sections:
            result['errors'].append('未找到题型标题，请检查HTML文件。')
            return result

        all_questions = []
        for type_raw, type_clean, section_html in sections:
            category, q_type = classify_question_type(type_clean)
            if category is None:
                result['errors'].append(f'无法识别的题型: {type_raw.strip()}')
                continue

            if page_type == 'homework':
                # 作业页面：提取 questionLi 块，逐题解析
                blocks = extract_question_blocks(section_html)
                if not blocks:
                    # 降级：按起始标签分割
                    question_starts = list(re.finditer(
                        r'<div[^>]*class="[^"]*questionLi[^"]*"[^>]*>',
                        section_html, re.DOTALL
                    ))
                    blocks = []
                    for i, qs in enumerate(question_starts):
                        s = qs.start()
                        e = question_starts[i + 1].start() if i + 1 < len(question_starts) else len(section_html)
                        blocks.append(section_html[s:e])

                for block in blocks:
                    if category == 'objective':
                        q = parse_homework_objective_question(block, q_type)
                    else:
                        q = parse_homework_subjective_question(block, q_type)
                    if q:
                        all_questions.append(q)
            else:
                # 考试页面：直接从 section 中按 h3 提取
                if category == 'objective':
                    items = parse_exam_objective_from_section(section_html, q_type)
                else:
                    items = parse_exam_subjective_from_section(section_html, q_type)
                all_questions.extend(items)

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

        if not all_questions and result['errors']:
            result['status'] = 'error'
        elif result['errors']:
            result['status'] = 'partial'
        else:
            result['status'] = 'ok'

    except Exception as e:
        result['status'] = 'error'
        result['errors'].append(f'解析异常: {str(e)}')

    return result


# ============================================================
#  扫描文件
# ============================================================
def scan_directory(target_dir):
    """扫描目录下所有HTML文件，返回文件信息列表。"""
    import glob
    files = []
    for filepath in sorted(glob.glob(os.path.join(target_dir, '*.html'))):
        page_type = detect_html_type_from_file(filepath)
        files.append({
            'path': filepath,
            'name': os.path.basename(filepath),
            'page_type': page_type,
            'checked': tk.BooleanVar(value=True),
            'status': '待处理',
            'question_count': '',
        })
    return files


# ============================================================
#  输出
# ============================================================
def _write_single_questions_block(f, q_by_type, type_order):
    """复用：按题型顺序写出题目块（题干+选项+参考答案）。"""
    for qt in type_order:
        if qt not in q_by_type:
            continue
        items = q_by_type[qt]
        f.write(f"{'─' * 30}\n  {qt}（共 {len(items)} 题）\n{'─' * 30}\n\n")
        for q in items:
            f.write(f"{q['number']}. 【{q['question_type']}】{q['stem']}\n")
            if q['options']:
                for opt in q['options']:
                    f.write(f"    {opt}\n")
            f.write(f"    参考答案：{q['correct_answer']}\n\n")


def output_results(results, output_dir, mode='per_file'):
    """
    输出结果。
    
    输出模式:
        'per_file'   — 按文件输出模式：每个源文件 → 独立 TXT + 汇总报告
        'single_file'— 单文件输出模式：所有试题合并至一个 TXT + 汇总报告
    
    文件命名规则:
        按文件模式:
            {源文件名}_题目答案.txt          — 每题完整内容
            batch_summary_{时间戳}.txt       — 汇总报告
        单文件模式:
            all_questions_{时间戳}.txt       — 全部试题合并文件
            batch_summary_{时间戳}.txt       — 汇总报告
    
    目录结构:
        {output_dir}/
        ├── xxx_题目答案.txt       (仅 per_file 模式)
        ├── yyy_题目答案.txt       (仅 per_file 模式)
        ├── all_questions_xxx.txt  (仅 single_file 模式)
        └── batch_summary_xxx.txt  (两种模式均生成)
    """
    os.makedirs(output_dir, exist_ok=True)
    timestamp = datetime.now().strftime('%Y%m%d_%H%M%S')
    timestamp_fmt = datetime.now().strftime('%Y-%m-%d %H:%M:%S')

    ok_results = [r for r in results if r['status'] in ('ok', 'partial')]
    err_results = [r for r in results if r['status'] == 'error']
    homework_files = [r for r in ok_results if r['page_type'] == 'homework']
    exam_files = [r for r in ok_results if r['page_type'] == 'exam']
    total_questions = sum(r['statistics'].get('total', 0) for r in ok_results)
    type_order = OBJECTIVE_TYPES + SUBJECTIVE_TYPES

    # 收集实际出现的题型
    actual_types = []
    for t in type_order:
        for r in ok_results:
            if t in r['statistics'].get('by_type', {}):
                actual_types.append(t)
                break

    # ──────────────────────────────────────────
    #  模式一：按文件输出（每个源文件独立TXT）
    # ──────────────────────────────────────────
    if mode == 'per_file':
        for r in results:
            if r['status'] not in ('ok', 'partial'):
                continue
            base_name = os.path.splitext(r['source'])[0]
            txt_path = os.path.join(output_dir, f'{base_name}_题目答案.txt')
            with open(txt_path, 'w', encoding='utf-8') as f:
                if r['title']:
                    f.write(f"{'作业' if r['page_type']=='homework' else '考试'}：{r['title']}\n")
                f.write(f"来源：{r['source']}\n")
                f.write(f"类型：{'作业页面' if r['page_type']=='homework' else '考试页面'}\n")
                f.write("=" * 60 + "\n\n")
                q_by_type = {}
                for q in r['questions']:
                    q_by_type.setdefault(q['question_type'], []).append(q)
                _write_single_questions_block(f, q_by_type, type_order)
                f.write("=" * 60 + f"\n  以上共 {len(r['questions'])} 道题\n")

    # ──────────────────────────────────────────
    #  模式二：单文件输出（全部试题合并）
    # ──────────────────────────────────────────
    else:
        merged_path = os.path.join(output_dir, f'all_questions_{timestamp}.txt')
        with open(merged_path, 'w', encoding='utf-8') as f:
            f.write("=" * 60 + "\n")
            f.write("        超星试题 统一输出（全部合并）\n")
            f.write("=" * 60 + "\n\n")
            f.write(f"提取时间: {timestamp_fmt}\n")
            f.write(f"包含文件数: {len(ok_results)} "
                    f"（作业: {len(homework_files)}  考试: {len(exam_files)}）\n")
            f.write(f"试题总数: {total_questions} 道\n\n")

            # 按文件分块，源文件之间用醒目的分隔板块标识
            for idx, r in enumerate(ok_results):
                page_label = '作业' if r['page_type'] == 'homework' else '考试'
                f.write("\n" + "█" * 60 + "\n")
                f.write(f"  [{idx + 1}/{len(ok_results)}] {r['source']}\n")
                f.write(f"  页面类型: {page_label}页面"
                        f"{'  |  ' + r['title'] if r['title'] else ''}\n")
                f.write(f"  试题总数: {r['statistics'].get('total', 0)} 道"
                        f"（客观题: {r['statistics'].get('objective', 0)}"
                        f"  主观题: {r['statistics'].get('subjective', 0)}）\n")
                f.write("█" * 60 + "\n\n")

                q_by_type = {}
                for q in r['questions']:
                    q_by_type.setdefault(q['question_type'], []).append(q)
                _write_single_questions_block(f, q_by_type, type_order)

            f.write("\n" + "=" * 60 + f"\n  以上共 {len(ok_results)} 个文件、"
                    f"{total_questions} 道题\n")

    # ──────────────────────────────
    #  汇总报告（两种模式均生成，以时间戳命名避免覆盖）
    # ──────────────────────────────
    summary_path = os.path.join(output_dir, f'batch_summary_{timestamp}.txt')

    with open(summary_path, 'w', encoding='utf-8') as f:
        f.write("=" * 60 + "\n")
        f.write("        超星试题 批量提取汇总报告\n")
        if mode != 'per_file':
            f.write("        [输出模式: 单文件合并]\n")
        else:
            f.write("        [输出模式: 按文件分拆]\n")
        f.write("=" * 60 + "\n\n")
        f.write(f"提取时间: {timestamp_fmt}\n")
        f.write(f"处理文件总数: {len(results)}\n")
        f.write(f"成功: {len(ok_results)}  失败: {len(err_results)}\n")
        f.write(f"  其中作业文件: {len(homework_files)}  考试文件: {len(exam_files)}\n")
        f.write(f"提取试题总数: {total_questions} 道\n\n")

        if ok_results:
            col_width = 28
            type_col_width = 6
            header = f"{'文件名':<{col_width}} {'类型':>4}"
            for t in actual_types:
                header += f" {t:>{type_col_width}}"
            header += f" {'合计':>{type_col_width}}"
            f.write("-" * 60 + "\n")
            f.write(header + "\n")
            f.write("-" * 60 + "\n")
            for r in ok_results:
                bt = r['statistics'].get('by_type', {})
                type_label = '作业' if r['page_type'] == 'homework' else '考试'
                row = f"{r['source']:<{col_width}} {type_label:>4}"
                row_total = 0
                for t in actual_types:
                    cnt = bt.get(t, 0)
                    row += f" {cnt:>{type_col_width}}"
                    row_total += cnt
                row += f" {row_total:>{type_col_width}}"
                f.write(row + "\n")
            f.write("-" * 60 + "\n\n")

            # 答案速查表
            has_obj = any(r['statistics'].get('objective', 0) > 0 for r in ok_results)
            if has_obj:
                f.write("=" * 60 + "\n")
                f.write("  答案速查表\n")
                f.write("=" * 60 + "\n\n")
                for r in ok_results:
                    f.write(f"【{r['source']}】\n")
                    for qt in OBJECTIVE_TYPES:
                        items = [q for q in r['questions'] if q['question_type'] == qt]
                        if not items:
                            continue
                        answers = '  '.join(f"{it['number']}.{it['correct_answer']}" for it in items)
                        f.write(f"  {qt}: {answers}\n")
                    f.write("\n")

            # 主观题一览
            has_subj = any(r['statistics'].get('subjective', 0) > 0 for r in ok_results)
            if has_subj:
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
                            stem_s = item['stem'][:60] + '...' if len(item['stem']) > 60 else item['stem']
                            f.write(f"    {item['number']}. {stem_s}\n")
                            corr_s = item['correct_answer'][:80] + '...' if len(item['correct_answer']) > 80 else item['correct_answer']
                            f.write(f"       正确答案: {corr_s}\n")
                        f.write("\n")

        if err_results:
            f.write("=" * 60 + "\n")
            f.write("  失败文件\n")
            f.write("=" * 60 + "\n\n")
            for r in err_results:
                for err in r.get('errors', []):
                    f.write(f"  [{r['source']}] {err}\n")

    return summary_path


# ============================================================
#  GUI 应用
# ============================================================
class ChaoXingExtractorGUI:
    """超星试题提取工具 GUI"""

    def __init__(self, root):
        self.root = root
        self.root.title("超星试题提取工具 v3.0")
        self.root.geometry("950x700")
        self.root.minsize(800, 550)

        # 加载配置
        cfg = load_config()
        self.input_dir = cfg.get('input_dir', APP_DIR)
        self.output_dir = cfg.get('output_dir', DEFAULT_OUTPUT_DIR)
        self.output_mode = cfg.get('output_mode', 'per_file')  # 输出模式

        # 启动时校验输出目录
        try:
            self.output_dir = validate_output_dir(self.output_dir)
        except (OSError, PermissionError) as e:
            self.output_dir = DEFAULT_OUTPUT_DIR
            validate_output_dir(self.output_dir)  # 兜底也要校验

        self.files = []           # 扫描到的文件列表
        self.processing = False   # 是否正在处理中
        self.process_queue = queue.Queue()  # 跨线程通信

        self._setup_style()
        self._build_ui()

        # 初始化状态显示
        self.process_queue.put(('update_status', ''))

        # 定时刷新日志队列
        self._poll_queue()

    def _setup_style(self):
        style = ttk.Style()
        style.theme_use('clam')
        style.configure('Title.TLabel', font=('Microsoft YaHei', 14, 'bold'))
        style.configure('Heading.TLabel', font=('Microsoft YaHei', 10, 'bold'))
        style.configure('Info.TLabel', font=('Microsoft YaHei', 9))
        style.configure('Success.TLabel', foreground='#2e7d32')
        style.configure('Error.TLabel', foreground='#c62828')
        style.configure('Warn.TLabel', foreground='#ef6c00')

    def _build_ui(self):
        # ── 顶部标题栏 ──
        title_frame = ttk.Frame(self.root, padding=(12, 10, 12, 5))
        title_frame.pack(fill=tk.X)
        ttk.Label(title_frame, text="📖 超星试题提取工具 v3.0", style='Title.TLabel').pack(side=tk.LEFT)
        ttk.Label(title_frame, text="自动识别作业/考试 • 批量提取 • 汇总报告",
                  style='Info.TLabel', foreground='#666').pack(side=tk.LEFT, padx=(15, 0))

        # ── 输入目录选择栏 ──
        dir_frame = ttk.Frame(self.root, padding=(12, 5))
        dir_frame.pack(fill=tk.X)
        ttk.Label(dir_frame, text="输入目录:", style='Heading.TLabel').pack(side=tk.LEFT)
        self.dir_var = tk.StringVar(value=self.input_dir)
        dir_entry = ttk.Entry(dir_frame, textvariable=self.dir_var, width=40)
        dir_entry.pack(side=tk.LEFT, padx=(8, 4), fill=tk.X, expand=True)
        ttk.Button(dir_frame, text="浏览...", command=self._browse_input_dir, width=7).pack(side=tk.LEFT, padx=2)
        ttk.Button(dir_frame, text="扫描", command=self._scan_dir, width=5).pack(side=tk.LEFT, padx=2)
        dir_entry.bind('<Return>', lambda e: self._scan_dir())

        # ── 输出目录选择栏 ──
        out_frame = ttk.Frame(self.root, padding=(12, 2))
        out_frame.pack(fill=tk.X)
        ttk.Label(out_frame, text="输出目录:", style='Heading.TLabel').pack(side=tk.LEFT)
        self.out_dir_var = tk.StringVar(value=self.output_dir)
        out_entry = ttk.Entry(out_frame, textvariable=self.out_dir_var, width=40)
        out_entry.pack(side=tk.LEFT, padx=(8, 4), fill=tk.X, expand=True)
        ttk.Button(out_frame, text="浏览...", command=self._browse_output_dir, width=7).pack(side=tk.LEFT, padx=2)
        ttk.Button(out_frame, text="打开", command=self._open_output_dir, width=5).pack(side=tk.LEFT, padx=2)
        out_entry.bind('<Return>', lambda e: self._apply_output_dir())
        out_entry.bind('<FocusOut>', lambda e: self._apply_output_dir())

        # ── 输出模式选择 ──
        mode_frame = ttk.Frame(self.root, padding=(12, 3))
        mode_frame.pack(fill=tk.X)
        ttk.Label(mode_frame, text="输出模式:", style='Heading.TLabel').pack(side=tk.LEFT)

        self.output_mode_var = tk.StringVar(value=self.output_mode)
        ttk.Radiobutton(mode_frame, text="按文件输出（每个源文件→独立TXT）",
                        variable=self.output_mode_var, value='per_file',
                        command=self._on_mode_changed).pack(side=tk.LEFT, padx=(8, 12))
        ttk.Radiobutton(mode_frame, text="单文件输出（全部试题合并至同一文件）",
                        variable=self.output_mode_var, value='single_file',
                        command=self._on_mode_changed).pack(side=tk.LEFT, padx=(0, 10))

        # ── 搜索与筛选栏 ──
        filter_frame = ttk.Frame(self.root, padding=(12, 3))
        filter_frame.pack(fill=tk.X)
        ttk.Label(filter_frame, text="搜索:", style='Info.TLabel').pack(side=tk.LEFT)
        self.search_var = tk.StringVar()
        self.search_var.trace_add('write', lambda *a: self._apply_filter())
        search_entry = ttk.Entry(filter_frame, textvariable=self.search_var, width=25)
        search_entry.pack(side=tk.LEFT, padx=(5, 15))

        ttk.Button(filter_frame, text="全选", command=self._select_all, width=5).pack(side=tk.LEFT, padx=2)
        ttk.Button(filter_frame, text="反选", command=self._invert_selection, width=5).pack(side=tk.LEFT, padx=2)
        ttk.Button(filter_frame, text="仅选作业", command=self._select_homework, width=7).pack(side=tk.LEFT, padx=2)
        ttk.Button(filter_frame, text="仅选考试", command=self._select_exam, width=7).pack(side=tk.LEFT, padx=2)

        # ── 文件列表 ──
        list_frame = ttk.Frame(self.root, padding=(12, 5))
        list_frame.pack(fill=tk.BOTH, expand=True)

        columns = ('checked', 'filename', 'type', 'questions', 'status')
        self.tree = ttk.Treeview(list_frame, columns=columns, show='headings',
                                  selectmode='extended', height=12)
        self.tree.heading('checked', text='✓')
        self.tree.heading('filename', text='文件名')
        self.tree.heading('type', text='类型')
        self.tree.heading('questions', text='题型分布')
        self.tree.heading('status', text='状态')

        self.tree.column('checked', width=35, anchor='center', stretch=False)
        self.tree.column('filename', width=260)
        self.tree.column('type', width=65, anchor='center', stretch=False)
        self.tree.column('questions', width=190)
        self.tree.column('status', width=90, anchor='center', stretch=False)

        tree_scrollbar = ttk.Scrollbar(list_frame, orient=tk.VERTICAL, command=self.tree.yview)
        self.tree.configure(yscrollcommand=tree_scrollbar.set)

        self.tree.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        tree_scrollbar.pack(side=tk.RIGHT, fill=tk.Y)

        # 点击切换勾选
        self.tree.bind('<Button-1>', self._on_tree_click)

        # ── 控制栏 ──
        ctrl_frame = ttk.Frame(self.root, padding=(12, 8))
        ctrl_frame.pack(fill=tk.X)

        self.extract_btn = ttk.Button(ctrl_frame, text="▶ 提取选中文件",
                                       command=self._start_extraction, width=18)
        self.extract_btn.pack(side=tk.LEFT, padx=(0, 10))

        self.stop_btn = ttk.Button(ctrl_frame, text="■ 停止", command=self._stop_extraction,
                                    width=7, state=tk.DISABLED)
        self.stop_btn.pack(side=tk.LEFT, padx=(0, 20))

        self.progress = ttk.Progressbar(ctrl_frame, mode='determinate', length=250)
        self.progress.pack(side=tk.LEFT, padx=(0, 10))

        self.progress_label = ttk.Label(ctrl_frame, text='就绪', style='Info.TLabel')
        self.progress_label.pack(side=tk.LEFT)

        # ── 日志区域 ──
        log_frame = ttk.Frame(self.root, padding=(12, 0, 12, 10))
        log_frame.pack(fill=tk.BOTH, expand=True)

        ttk.Label(log_frame, text="输出日志:", style='Heading.TLabel').pack(anchor=tk.W)
        log_container = ttk.Frame(log_frame)
        log_container.pack(fill=tk.BOTH, expand=True)

        self.log_text = tk.Text(log_container, height=8, wrap=tk.WORD, font=('Consolas', 9),
                                 bg='#1e1e1e', fg='#d4d4d4', insertbackground='white',
                                 state=tk.DISABLED)
        log_scroll = ttk.Scrollbar(log_container, orient=tk.VERTICAL, command=self.log_text.yview)
        self.log_text.configure(yscrollcommand=log_scroll.set)
        self.log_text.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        log_scroll.pack(side=tk.RIGHT, fill=tk.Y)

        # ── 底部状态栏 ──
        bottom_frame = ttk.Frame(self.root, padding=(12, 3, 12, 8))
        bottom_frame.pack(fill=tk.X)
        self.output_status_label = ttk.Label(bottom_frame, text='',
                                              style='Info.TLabel', foreground='#2e7d32')
        self.output_status_label.pack(side=tk.LEFT)
        ttk.Button(bottom_frame, text="打开输出目录", command=self._open_output_dir, width=12).pack(side=tk.RIGHT)

    # ─── 功能方法 ───

    def _log(self, msg, tag=None):
        """写入日志。"""
        self.process_queue.put(('log', (msg, tag)))

    def _browse_input_dir(self):
        path = filedialog.askdirectory(title="选择HTML文件所在目录")
        if path:
            self.dir_var.set(path)
            self.input_dir = path
            self._save_current_config()
            self._scan_dir()

    def _browse_output_dir(self):
        path = filedialog.askdirectory(title="选择输出目录")
        if path:
            self._set_output_dir(path)

    def _apply_output_dir(self):
        """当用户在输出目录输入框中按回车或失去焦点时触发。"""
        path = self.out_dir_var.get().strip()
        if path and path != self.output_dir:
            self._set_output_dir(path)

    def _set_output_dir(self, path):
        """设置输出目录，校验并更新UI。"""
        try:
            abs_path = validate_output_dir(path)
            self.output_dir = abs_path
            self.out_dir_var.set(abs_path)
            self._save_current_config()
            self._log(f"[配置] 输出目录已更新: {abs_path}")
            self.process_queue.put(('update_status', ''))
        except (OSError, PermissionError) as e:
            messagebox.showerror("目录错误", f"无法使用该输出目录:\n{e}")
            self.out_dir_var.set(self.output_dir)

    def _on_mode_changed(self):
        """输出模式切换时保存配置并记录日志。"""
        new_mode = self.output_mode_var.get()
        self.output_mode = new_mode
        self._save_current_config()
        mode_label = '按文件输出' if new_mode == 'per_file' else '单文件合并输出'
        self._log(f"[配置] 输出模式已切换为: {mode_label}")

    def _save_current_config(self):
        """保存当前设置到配置文件。"""
        save_config({
            'output_dir': self.output_dir,
            'input_dir': self.input_dir,
            'output_mode': self.output_mode_var.get()
        })

    def _open_output_dir(self):
        os.makedirs(self.output_dir, exist_ok=True)
        os.startfile(self.output_dir)

    def _scan_dir(self):
        target = self.dir_var.get()
        if not os.path.isdir(target):
            messagebox.showwarning("路径错误", f"目录不存在: {target}")
            return
        self._log(f"[扫描] 正在扫描目录: {target}")
        self.input_dir = target
        self._save_current_config()
        self.files = scan_directory(target)
        self._refresh_file_list()
        self._log(f"[扫描] 发现 {len(self.files)} 个HTML文件 "
                  f"(作业: {sum(1 for f in self.files if f['page_type']=='homework')}"
                  f"  考试: {sum(1 for f in self.files if f['page_type']=='exam')})")

    def _refresh_file_list(self):
        """刷新Treeview显示。"""
        self.tree.delete(*self.tree.get_children())
        search_term = self.search_var.get().lower()

        for idx, f in enumerate(self.files):
            if search_term and search_term not in f['name'].lower():
                continue
            check_mark = '☑' if f['checked'].get() else '☐'
            type_label = '📝作业' if f['page_type'] == 'homework' else ('📋考试' if f['page_type'] == 'exam' else '❓未知')
            tags = ()
            if f['status'] == '已完成':
                tags = ('done',)
            elif f['status'] == '失败':
                tags = ('error',)
            elif f['status'] == '处理中...':
                tags = ('processing',)

            self.tree.insert('', tk.END, iid=str(idx),
                             values=(check_mark, f['name'], type_label, f['question_count'], f['status']),
                             tags=tags)

        self.tree.tag_configure('done', foreground='#2e7d32')
        self.tree.tag_configure('error', foreground='#c62828')
        self.tree.tag_configure('processing', foreground='#0d47a1')

    def _apply_filter(self):
        self._refresh_file_list()

    def _on_tree_click(self, event):
        """点击Treeview区域时切换勾选或选择。"""
        region = self.tree.identify_region(event.x, event.y)
        column = self.tree.identify_column(event.x)
        item = self.tree.identify_row(event.y)

        if not item:
            return

        idx = int(item)
        if column == '#0' or column == '#1':
            # 点击了复选框列，切换勾选
            current = self.files[idx]['checked'].get()
            self.files[idx]['checked'].set(not current)
            self._refresh_file_list()

    def _select_all(self):
        for f in self.files:
            f['checked'].set(True)
        self._refresh_file_list()

    def _invert_selection(self):
        for f in self.files:
            f['checked'].set(not f['checked'].get())
        self._refresh_file_list()

    def _select_homework(self):
        for f in self.files:
            f['checked'].set(f['page_type'] == 'homework')
        self._refresh_file_list()

    def _select_exam(self):
        for f in self.files:
            f['checked'].set(f['page_type'] == 'exam')
        self._refresh_file_list()

    def _get_selected_files(self):
        return [f for f in self.files if f['checked'].get()]

    def _start_extraction(self):
        selected = self._get_selected_files()
        if not selected:
            messagebox.showinfo("提示", "请至少勾选一个文件。")
            return
        if self.processing:
            messagebox.showinfo("提示", "正在处理中，请等待当前任务完成。")
            return

        self.processing = True
        self.extract_btn.configure(state=tk.DISABLED)
        self.stop_btn.configure(state=tk.NORMAL)
        self._log(f"[开始] 已选择 {len(selected)} 个文件，开始提取...")
        self._log("-" * 50)

        t = threading.Thread(target=self._extraction_worker, args=(selected,), daemon=True)
        t.start()

    def _stop_extraction(self):
        self.processing = False
        self._log("[停止] 用户中断处理")
        self.stop_btn.configure(state=tk.DISABLED)

    def _extraction_worker(self, selected_files):
        """后台提取线程。"""
        results = []
        total = len(selected_files)
        self.process_queue.put(('progress_max', total))
        self.process_queue.put(('progress', 0))

        for i, finfo in enumerate(selected_files):
            if not self.processing:
                break

            filepath = finfo['path']
            filename = finfo['name']
            finfo['status'] = '处理中...'
            self.process_queue.put(('update_row', ()))
            self._log(f"[{i + 1}/{total}] 处理 {filename} ...")

            try:
                result = parse_html_file(filepath)
                results.append(result)

                if result['status'] in ('ok', 'partial'):
                    qt_str = '  '.join(f'{t}:{c}' for t, c in result['statistics'].get('by_type', {}).items())
                    finfo['status'] = '已完成'
                    finfo['question_count'] = qt_str
                    self._log(f"  ✓ {filename} 提取完成 "
                              f"（{result['page_type']}页面，共{result['statistics']['total']}题: {qt_str}）"
                              + (' [有警告]' if result['errors'] else ''))
                else:
                    finfo['status'] = '失败'
                    self._log(f"  ✗ {filename} 提取失败: {'; '.join(result['errors'])}")

            except Exception as e:
                finfo['status'] = '失败'
                self._log(f"  ✗ {filename} 异常: {e}")

            self.process_queue.put(('progress', i + 1))
            self.process_queue.put(('update_row', ()))

        if not self.processing and len(results) < len(selected_files):
            self._log("[中断] 处理已停止")

        # 输出结果
        if results:
            try:
                ok_results = [r for r in results if r['status'] in ('ok', 'partial')]
                self._log("-" * 50)
                self._log(f"[输出] 正在生成报告到 {self.output_dir} ...")
                # 确保输出目录在生成时再次校验（防止运行中被删除）
                validate_output_dir(self.output_dir)
                summary_path = output_results(results, self.output_dir, mode=self.output_mode_var.get())
                self._log(f"  → 汇总报告: {summary_path}")

                ok_count = len(ok_results)
                err_count = len(results) - ok_count
                total_q = sum(r['statistics'].get('total', 0) for r in ok_results)
                hw_count = sum(1 for r in ok_results if r['page_type'] == 'homework')
                ex_count = sum(1 for r in ok_results if r['page_type'] == 'exam')

                self._log(f"[完成] 成功: {ok_count} (作业{hw_count}/考试{ex_count})  "
                          f"失败: {err_count}  总题数: {total_q}")
                self._log("=" * 50)
            except Exception as e:
                self._log(f"[错误] 输出结果失败: {e}")

        self.process_queue.put(('done', ()))
        self.processing = False

    def _poll_queue(self):
        """定时轮询跨线程消息队列，更新GUI。"""
        try:
            while True:
                msg_type, data = self.process_queue.get_nowait()
                if msg_type == 'log':
                    msg, tag = data
                    self._write_log(msg, tag)
                elif msg_type == 'update_row':
                    self._refresh_file_list()
                elif msg_type == 'progress':
                    self.progress['value'] = data
                    self.progress_label.configure(text=f"{data}/{self.progress['maximum']} 完成")
                elif msg_type == 'progress_max':
                    self.progress['maximum'] = data
                    self.progress['value'] = 0
                elif msg_type == 'done':
                    self.extract_btn.configure(state=tk.NORMAL)
                    self.stop_btn.configure(state=tk.DISABLED)
                    self.progress_label.configure(text='就绪')
                elif msg_type == 'update_status':
                    mode_label = '按文件输出' if self.output_mode_var.get() == 'per_file' else '单文件合并'
                    self.output_status_label.configure(
                        text=f"输出: {self.output_dir}  ✓可写  |  模式: {mode_label}")
        except queue.Empty:
            pass
        self.root.after(100, self._poll_queue)

    def _write_log(self, msg, tag=None):
        """写入日志文本区域。"""
        self.log_text.configure(state=tk.NORMAL)
        timestamp = time.strftime('%H:%M:%S')
        self.log_text.insert(tk.END, f"[{timestamp}] {msg}\n")
        if tag:
            # 对最后一行加 tag（简化处理）
            pass
        self.log_text.see(tk.END)
        self.log_text.configure(state=tk.DISABLED)


# ============================================================
#  入口
# ============================================================
if __name__ == '__main__':
    root = tk.Tk()
    app = ChaoXingExtractorGUI(root)

    # 启动时自动扫描当前目录
    root.after(200, app._scan_dir)

    root.mainloop()
