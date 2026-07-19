#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
PDF论文双栏文字提取工具
功能：遍历指定文件夹，提取PDF正文文字（区分双栏），去除页眉页脚等无关信息
依赖：pip install pdfplumber
"""

import os
import re
import pdfplumber
from pathlib import Path


def is_header_or_footer(text, page_height, y_position, page_num_text=None):
    """
    判断是否为页眉、页脚、页码等无关内容
    
    Args:
        text: 文本内容
        page_height: 页面高度
        y_position: 文本的y坐标位置
        page_num_text: 当前页码文本（用于匹配页码）
    
    Returns:
        bool: 是否为无关内容
    """
    if not text or not text.strip():
        return True
    
    text_stripped = text.strip()
    
    # 1. 位置判断：页眉（顶部10%）或页脚（底部10%）
    top_margin = page_height * 0.08
    bottom_margin = page_height * 0.92
    
    # 2. 页码模式
    page_number_patterns = [
        r'^\d+$',  # 纯数字
        r'^\d+\s*/\s*\d+$',  # 如 "1 / 10"
        r'^Page\s+\d+',  # 如 "Page 1"
        r'^-\s*\d+\s*-$',  # 如 "- 1 -"
    ]
    
    for pattern in page_number_patterns:
        if re.match(pattern, text_stripped, re.IGNORECASE):
            return True
    
    # 3. DOI模式
    doi_patterns = [
        r'doi[:\s]',  # DOI:
        r'10\.\d{4,}/',  # DOI编号格式
        r'https?://doi\.org/',
    ]
    for pattern in doi_patterns:
        if re.search(pattern, text_stripped, re.IGNORECASE):
            return True
    
    # 4. 期刊信息常见模式
    journal_patterns = [
        r'©\s*\d{4}',  # 版权年份
        r'All rights reserved',
        r'Received[:\s]',
        r'Accepted[:\s]',
        r'Published[:\s]',
        r'Correspondence[:\s]',
        r'E-mail[:\s]',
        r'Vol\.?\s*\d+',
        r'No\.?\s*\d+',
        r'pp\.?\s*\d+',
        r'ISSN',
        r'Copyright',
    ]
    for pattern in journal_patterns:
        if re.search(pattern, text_stripped, re.IGNORECASE):
            return True
    
    # 5. 页眉常见内容（短文本在顶部）
    if y_position < top_margin and len(text_stripped) < 100:
        # 期刊名、文章标题缩写等
        return True
    
    # 6. 页脚常见内容（短文本在底部）
    if y_position > bottom_margin and len(text_stripped) < 100:
        return True
    
    return False


def extract_text_from_pdf(pdf_path):
    """
    从PDF文件中提取正文文字，区分双栏
    
    Args:
        pdf_path: PDF文件路径
    
    Returns:
        str: 提取的正文内容
    """
    extracted_text = []
    
    with pdfplumber.open(pdf_path) as pdf:
        for page_num, page in enumerate(pdf.pages, 1):
            page_width = page.width
            page_height = page.height
            
            # 提取页面所有文字块，包含坐标信息
            words = page.extract_words(
                keep_blank_chars=True,
                x_tolerance=3,
                y_tolerance=3
            )
            
            if not words:
                continue
            
            # 检测是否为双栏排版
            # 方法：分析文字块的x坐标分布
            x_positions = [w['x0'] for w in words]
            if len(x_positions) < 2:
                continue
                
            # 计算页面中点
            mid_x = page_width / 2
            
            # 统计左右两侧的文字块数量
            left_words = [w for w in words if w['x1'] < mid_x + 20]  # 左栏（稍微放宽边界）
            right_words = [w for w in words if w['x0'] > mid_x - 20]  # 右栏
            
            # 判断是否为双栏：两侧都有足够文字
            is_two_column = len(left_words) > 5 and len(right_words) > 5
            
            if is_two_column:
                # 双栏处理：分别提取左右栏
                left_text = extract_column_text(left_words, page_height)
                right_text = extract_column_text(right_words, page_height)
                
                # 合并：先左栏后右栏
                page_text = left_text + '\n' + right_text
            else:
                # 单栏处理
                page_text = extract_column_text(words, page_height)
            
            if page_text.strip():
                extracted_text.append(f"\n--- Page {page_num} ---\n")
                extracted_text.append(page_text)
    
    return '\n'.join(extracted_text)


def extract_column_text(words, page_height):
    """
    从一栏文字块中提取有序文本
    
    Args:
        words: 文字块列表（包含坐标信息）
        page_height: 页面高度
    
    Returns:
        str: 提取的文本
    """
    if not words:
        return ""
    
    # 按y坐标（从上到下）排序，然后按x坐标（从左到右）排序
    words_sorted = sorted(words, key=lambda w: (round(w['top'] / 5), w['x0']))
    
    lines = []
    current_line = []
    current_y = None
    
    for word in words_sorted:
        # 判断是否为新行（y坐标变化超过阈值）
        y_rounded = round(word['top'] / 5)
        
        if current_y is None or abs(y_rounded - current_y) > 0:
            # 保存当前行
            if current_line:
                line_text = ' '.join(current_line)
                # 过滤页眉页脚
                if not is_header_or_footer(line_text, page_height, word['top']):
                    lines.append(line_text)
            current_line = [word['text']]
            current_y = y_rounded
        else:
            # 同一行，判断是否需要空格
            if current_line:
                last_word = words_sorted[words_sorted.index(word) - 1] if words_sorted.index(word) > 0 else None
                if last_word and word['x0'] - last_word['x1'] > 5:
                    current_line.append(' ')
            current_line.append(word['text'])
    
    # 处理最后一行
    if current_line:
        line_text = ' '.join(current_line)
        if words_sorted:
            last_y = words_sorted[-1]['top']
            if not is_header_or_footer(line_text, page_height, last_y):
                lines.append(line_text)
    
    return '\n'.join(lines)


def clean_text(text):
    """
    清理提取的文本
    
    Args:
        text: 原始文本
    
    Returns:
        str: 清理后的文本
    """
    # 移除多余的空行
    text = re.sub(r'\n{3,}', '\n\n', text)
    
    # 移除行内多余空格
    text = re.sub(r' +', ' ', text)
    
    # 移除每行首尾空格
    lines = [line.strip() for line in text.split('\n')]
    text = '\n'.join(lines)
    
    # 移除空行但保留段落结构
    text = '\n'.join([line for line in text.split('\n') if line.strip()])
    
    return text.strip()


def process_pdf_folder(input_folder, output_folder=None):
    """
    处理文件夹中的所有PDF文件
    
    Args:
        input_folder: 输入文件夹路径
        output_folder: 输出文件夹路径（默认为输入文件夹）
    """
    input_path = Path(input_folder)
    
    if not input_path.exists():
        print(f"错误：文件夹不存在 - {input_folder}")
        return
    
    if output_folder is None:
        output_path = input_path
    else:
        output_path = Path(output_folder)
        output_path.mkdir(parents=True, exist_ok=True)
    
    # 查找所有PDF文件
    pdf_files = list(input_path.glob("*.pdf")) + list(input_path.glob("*.PDF"))
    
    if not pdf_files:
        print(f"在 {input_folder} 中未找到PDF文件")
        return
    
    print(f"找到 {len(pdf_files)} 个PDF文件")
    print("=" * 50)
    
    for pdf_file in pdf_files:
        print(f"\n正在处理: {pdf_file.name}")
        
        try:
            # 提取文本
            raw_text = extract_text_from_pdf(str(pdf_file))
            
            # 清理文本
            cleaned_text = clean_text(raw_text)
            
            # 生成输出文件名
            output_file = output_path / f"{pdf_file.stem}.txt"
            
            # 保存文本
            with open(output_file, 'w', encoding='utf-8') as f:
                f.write(cleaned_text)
            
            print(f"  ✓ 已保存: {output_file.name}")
            print(f"  字数: {len(cleaned_text)} 字符")
            
        except Exception as e:
            print(f"  ✗ 处理失败: {str(e)}")
    
    print("\n" + "=" * 50)
    print("处理完成！")


def main():
    """主函数"""
    import argparse
    
    parser = argparse.ArgumentParser(
        description='PDF论文双栏文字提取工具',
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
使用示例:
  python pdf_to_txt_extractor.py -i ./papers
  python pdf_to_txt_extractor.py -i ./papers -o ./output
        """
    )
    
    parser.add_argument(
        '-i', '--input',
        required=True,
        help='输入文件夹路径（包含PDF文件）'
    )
    
    parser.add_argument(
        '-o', '--output',
        default=None,
        help='输出文件夹路径（默认为输入文件夹）'
    )
    
    args = parser.parse_args()
    
    process_pdf_folder(args.input, args.output)


if __name__ == "__main__":
    # 如果没有命令行参数，使用交互式输入
    import sys
    
    if len(sys.argv) == 1:
        print("=" * 50)
        print("PDF论文双栏文字提取工具")
        print("=" * 50)
        
        input_folder = input("请输入PDF文件夹路径: ").strip().strip('"')
        
        if not input_folder:
            print("错误：未提供文件夹路径")
            sys.exit(1)
        
        output_folder = input("请输入输出文件夹路径（直接回车使用输入文件夹）: ").strip().strip('"')
        
        if not output_folder:
            output_folder = None
        
        process_pdf_folder(input_folder, output_folder)
    else:
        main()
