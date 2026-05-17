#!/usr/bin/env python3
"""
Web of Science 文献批量下载工具 v2
支持通过 DOI、PubMed ID、Sci-Hub 镜像下载论文 PDF
"""

import re
import os
import sys
import time
import json
import ssl
import urllib.request
import urllib.error
from urllib.parse import quote, unquote
from pathlib import Path

# 禁用 SSL 验证（某些网站需要）
ssl._create_default_https_context = ssl._create_unverified_context

# ============ 配置区域 ============
# Sci-Hub 镜像（按优先级排序，可能需要更新）
SCIHUB_MIRRORS = [
    "https://sci-hub.se",
    "https://sci-hub.st", 
    "https://sci-hub.ru",
    "https://sci-hub.wf",
    "https://sci-hub.ren",
]

# Unpaywall API（用于获取开放获取链接）
UNPAYWALL_API = "https://api.unpaywall.org/v2"
UNPAYWALL_EMAIL = "your_email@example.com"  # 请替换为你的邮箱

# 下载延迟（秒），避免请求过快
DOWNLOAD_DELAY = 2

# 输出目录
OUTPUT_DIR = Path(r"C:\Users\44199\Downloads\papers")
OUTPUT_DIR.mkdir(exist_ok=True)

# 已下载记录文件
PROGRESS_FILE = Path(r"C:\Users\44199\Downloads\download_progress.json")

# 默认输入文件
DEFAULT_INPUT_FILE = r"C:\Users\44199\Downloads\savedrecs.txt"

# ============ 解析 Web of Science 记录 ============

class WOSRecord:
    """解析单条 Web of Science 记录"""
    
    def __init__(self, raw_text):
        self.raw = raw_text
        self.fields = self._parse()
    
    def _parse(self):
        """解析字段 - 改进版"""
        fields = {}
        lines = self.raw.strip().split('\n')
        current_field = None
        current_value = []
        
        for line in lines:
            # 检测新字段（2个大写字母 + 空格）
            if len(line) >= 2 and line[:2].isalpha() and line[:2].isupper():
                if len(line) == 2 or line[2] == ' ':
                    # 保存上一个字段
                    if current_field:
                        fields[current_field] = '\n'.join(current_value).strip()
                    # 开始新字段
                    current_field = line[:2]
                    current_value = [line[3:] if len(line) > 3 else '']
                    continue
            
            # 续行（以空格开头）
            if current_field is not None:
                current_value.append(line)
        
        # 保存最后一个字段
        if current_field:
            fields[current_field] = '\n'.join(current_value).strip()
        
        return fields
    
    @property
    def doi(self):
        doi = self.fields.get('DI', '').strip()
        # 清理 DOI
        doi = doi.replace('https://doi.org/', '').replace('http://doi.org/', '')
        return doi
    
    @property
    def pmid(self):
        return self.fields.get('PM', '').strip()
    
    @property
    def title(self):
        return self.fields.get('TI', 'Unknown').replace('\n', ' ')
    
    @property
    def authors(self):
        return self.fields.get('AU', '').replace('\n', ', ')
    
    @property
    def journal(self):
        return self.fields.get('SO', 'Unknown')
    
    @property
    def year(self):
        return self.fields.get('PY', '')
    
    def get_safe_filename(self, max_len=80):
        """生成安全的文件名"""
        # 使用标题前几个单词
        title_clean = self.title.replace('\n', ' ')
        title_words = title_clean.split()[:5]
        short_title = '_'.join(title_words)
        # 清理非法字符
        safe = re.sub(r'[<>:"/\\|?*]', '', short_title)
        safe = re.sub(r'[\s\.,;:!?]+', '_', safe)
        safe = safe.strip('_')
        # 添加年份和作者首字母
        first_author = 'Unknown'
        if self.authors:
            first = self.authors.split(',')[0].strip()
            if first:
                first_author = first.split()[-1] if ' ' in first else first
        
        filename = f"{self.year}_{first_author}_{safe[:max_len]}"
        return filename.strip('_')


def parse_wos_file(filepath):
    """解析 Web of Science 导出文件 - 改进版"""
    with open(filepath, 'r', encoding='utf-8-sig') as f:
        content = f.read()
    
    records = []
    
    # 方法1: 按 PT 字段分割（更可靠）
    # 找到 ER 结束标记之间的内容
    pattern = r'PT\s+([A-Z])\s+(.*?)(?=\nER\s*\n|\Z)'
    matches = re.findall(pattern, content, re.DOTALL)
    
    for match in matches:
        record_text = f"PT {match[0]}\n{match[1]}\nER"
        records.append(WOSRecord(record_text))
    
    # 如果方法1失败，尝试方法2
    if not records:
        print("Trying alternative parsing method...")
        # 按 PT J 分割
        parts = re.split(r'\n(?=PT\s+J\s)', content)
        for part in parts:
            if part.strip().startswith('PT'):
                records.append(WOSRecord(part))
    
    return records


# ============ 下载方法 ============

class PaperDownloader:
    """论文下载器"""
    
    def __init__(self):
        self.progress = self._load_progress()
        self.headers = {
            'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36',
            'Accept': 'text/html,application/xhtml+xml,application/xml;q=0.9,image/webp,*/*;q=0.8',
            'Accept-Language': 'en-US,en;q=0.5',
        }
    
    def _load_progress(self):
        """加载下载进度"""
        if PROGRESS_FILE.exists():
            try:
                with open(PROGRESS_FILE, 'r', encoding='utf-8') as f:
                    return json.load(f)
            except:
                pass
        return {'completed': [], 'failed': []}
    
    def _save_progress(self):
        """保存下载进度"""
        with open(PROGRESS_FILE, 'w', encoding='utf-8') as f:
            json.dump(self.progress, f, indent=2, ensure_ascii=False)
    
    def _download_file(self, url, output_path, timeout=30):
        """下载文件"""
        try:
            req = urllib.request.Request(url, headers=self.headers)
            
            # 创建 opener 并禁用 SSL 验证
            ctx = ssl.create_default_context()
            ctx.check_hostname = False
            ctx.verify_mode = ssl.CERT_NONE
            
            opener = urllib.request.build_opener(
                urllib.request.HTTPSHandler(context=ctx)
            )
            
            with opener.open(req, timeout=timeout) as response:
                content_type = response.headers.get('Content-Type', '')
                content_length = response.headers.get('Content-Length')
                data = response.read()
                
                # 检查是否是PDF（通过文件头或内容类型）
                is_pdf = (
                    data[:4] == b'%PDF' or 
                    'pdf' in content_type.lower() or
                    (content_length and int(content_length) > 10000 and b'%PDF' in data[:1000])
                )
                
                if is_pdf and len(data) > 1000:  # 确保不是错误页面
                    with open(output_path, 'wb') as f:
                        f.write(data)
                    return True, f"Success ({len(data)} bytes)"
                else:
                    # 尝试检测是否是HTML错误页面
                    try:
                        text = data[:2000].decode('utf-8', errors='ignore')
                        if '<html' in text.lower() or '<!doctype' in text.lower():
                            return False, f"Got HTML page instead of PDF"
                    except:
                        pass
                    return False, f"Not a valid PDF (size: {len(data)} bytes)"
                    
        except urllib.error.HTTPError as e:
            return False, f"HTTP {e.code}: {e.reason}"
        except urllib.error.URLError as e:
            return False, f"URL Error: {e.reason}"
        except Exception as e:
            return False, f"Error: {str(e)}"
    
    def try_doi_direct(self, doi):
        """尝试直接从 DOI 解析获取 PDF"""
        if not doi:
            return None
        
        try:
            # 跟随 DOI 重定向
            doi_url = f"https://doi.org/{doi}"
            req = urllib.request.Request(doi_url, headers=self.headers, method='HEAD')
            
            ctx = ssl.create_default_context()
            ctx.check_hostname = False
            ctx.verify_mode = ssl.CERT_NONE
            
            opener = urllib.request.build_opener(
                urllib.request.HTTPSHandler(context=ctx),
                urllib.request.HTTPRedirectHandler()
            )
            
            with opener.open(req, timeout=10) as response:
                final_url = response.geturl()
                
                # 尝试构造 PDF URL（常见模式）
                pdf_patterns = [
                    # ScienceDirect
                    (r'sciencedirect\.com/science/article/pii/([^/?]+)', 
                     lambda m: f"https://www.sciencedirect.com/science/article/pii/{m.group(1)}/pdfft"),
                    # Wiley
                    (r'wiley\.com/doi/([^/?]+)', 
                     lambda m: f"https://onlinelibrary.wiley.com/doi/pdf/{m.group(1)}"),
                    # Springer
                    (r'springer\.com/article/([^/?]+)', 
                     lambda m: f"https://link.springer.com/content/pdf/{m.group(1)}.pdf"),
                    # ACS
                    (r'pubs\.acs\.org/doi/([^/?]+)', 
                     lambda m: f"https://pubs.acs.org/doi/pdf/{m.group(1)}"),
                ]
                
                for pattern, builder in pdf_patterns:
                    match = re.search(pattern, final_url)
                    if match:
                        return builder(match)
                        
        except Exception as e:
            pass
        
        return None
    
    def try_unpaywall(self, doi):
        """尝试从 Unpaywall 获取开放获取链接"""
        if not doi:
            return None
        
        try:
            url = f"{UNPAYWALL_API}/{quote(doi, safe='')}?email={UNPAYWALL_EMAIL}"
            
            ctx = ssl.create_default_context()
            ctx.check_hostname = False
            ctx.verify_mode = ssl.CERT_NONE
            
            req = urllib.request.Request(url, headers=self.headers)
            
            opener = urllib.request.build_opener(
                urllib.request.HTTPSHandler(context=ctx)
            )
            
            with opener.open(req, timeout=10) as response:
                data = json.loads(response.read().decode())
                
                if data.get('is_oa'):
                    best_oa = data.get('best_oa_location', {})
                    if best_oa:
                        # 优先使用 PDF 链接
                        pdf_url = best_oa.get('url_for_pdf')
                        if pdf_url:
                            return pdf_url
                        # 否则使用 landing page
                        landing = best_oa.get('url_for_landing_page')
                        if landing:
                            return landing
        except Exception as e:
            print(f"    Unpaywall error: {e}")
        
        return None
    
    def try_pubmed_central(self, pmid):
        """尝试从 PubMed Central 下载"""
        if not pmid:
            return None
        
        try:
            # 使用 E-utilities API 检查 PMC
            url = f"https://eutils.ncbi.nlm.nih.gov/entrez/eutils/elink.fcgi?dbfrom=pubmed&id={pmid}&cmd=prlinks&retmode=json"
            
            ctx = ssl.create_default_context()
            ctx.check_hostname = False
            ctx.verify_mode = ssl.CERT_NONE
            
            req = urllib.request.Request(url, headers=self.headers)
            
            opener = urllib.request.build_opener(
                urllib.request.HTTPSHandler(context=ctx)
            )
            
            with opener.open(req, timeout=10) as response:
                data = json.loads(response.read().decode())
                
                # 检查是否有 PMC 链接
                if 'linksets' in data:
                    for linkset in data['linksets']:
                        if 'linksetdbs' in linkset:
                            for linkdb in linkset['linksetdbs']:
                                if linkdb.get('dbto') == 'pmc':
                                    pmcid = linkdb.get('links', [None])[0]
                                    if pmcid:
                                        return f"https://www.ncbi.nlm.nih.gov/pmc/articles/PMC{pmcid}/pdf/"
        except Exception as e:
            print(f"    PMC API error: {e}")
        
        return None
    
    def try_publisher_direct(self, doi):
        """尝试直接从出版社下载（适用于开放获取期刊）"""
        if not doi:
            return None
        
        doi_patterns = [
            # MDPI
            (r'10\.3390/(.+)', lambda m: f"https://www.mdpi.com/{m.group(1).replace('/', '-')}/pdf"),
            # PLOS
            (r'10\.1371/(.+)', lambda m: f"https://journals.plos.org/plosone/article/file?id={m.group(1)}&type=printable"),
            # Frontiers
            (r'10\.3389/(.+)', lambda m: f"https://www.frontiersin.org/articles/{m.group(0)}/pdf"),
            # Hindawi
            (r'10\.1155/(\d+)/(\d+)', lambda m: f"https://downloads.hindawi.com/journals/{m.group(1)}/{m.group(2)}.pdf"),
            # Springer Open / BMC
            (r'10\.1186/(.+)', lambda m: f"https://link.springer.com/content/pdf/10.1186/{m.group(1)}.pdf"),
            # Nature Open Access
            (r'10\.1038/(.+)', lambda m: f"https://www.nature.com/articles/{m.group(1)}.pdf"),
            # PeerJ
            (r'10\.7717/peerj\.(\d+)', lambda m: f"https://peerj.com/articles/{m.group(1)}.pdf"),
            # eLife
            (r'10\.7554/eLife\.(\d+)', lambda m: f"https://elifesciences.org/articles/{m.group(1)}.pdf"),
        ]
        
        for pattern, builder in doi_patterns:
            match = re.match(pattern, doi)
            if match:
                try:
                    return builder(match)
                except:
                    pass
        
        return None
    
    def try_scihub(self, doi):
        """尝试从 Sci-Hub 下载"""
        if not doi:
            return None
        
        for mirror in SCIHUB_MIRRORS:
            try:
                scihub_url = f"{mirror}/{doi}"
                print(f"    Trying Sci-Hub: {scihub_url[:50]}...")
                
                ctx = ssl.create_default_context()
                ctx.check_hostname = False
                ctx.verify_mode = ssl.CERT_NONE
                
                req = urllib.request.Request(scihub_url, headers=self.headers)
                
                opener = urllib.request.build_opener(
                    urllib.request.HTTPSHandler(context=ctx),
                    urllib.request.HTTPRedirectHandler()
                )
                
                with opener.open(req, timeout=20) as response:
                    html = response.read().decode('utf-8', errors='ignore')
                    
                    # 多种 Sci-Hub PDF 链接模式
                    patterns = [
                        # iframe src
                        r'<iframe[^>]+src=["\']([^"\']+\.pdf[^"\']*)["\']',
                        r'<iframe[^>]+src=["\']([^"\']+)["\'][^>]*\.pdf',
                        # embed src
                        r'<embed[^>]+src=["\']([^"\']+\.pdf[^"\']*)["\']',
                        r'<embed[^>]+src=["\']([^"\']+)["\'][^>]*\.pdf',
                        # location.href
                        r'location\.href\s*=\s*["\']([^"\']+\.pdf[^"\']*)["\']',
                        r'location\.href\s*=\s*["\']([^"\']+)["\']',
                        # button onclick
                        r'<button[^>]+onclick=["\'][^"\']*location\.href=["\']([^"\']+)["\']',
                        # direct link
                        r'href=["\']([^"\']+\.pdf[^"\']*)["\']',
                        # src attribute with pdf
                        r'src=["\']([^"\']+\.pdf[^"\']*)["\']',
                    ]
                    
                    for pattern in patterns:
                        match = re.search(pattern, html, re.IGNORECASE)
                        if match:
                            pdf_url = match.group(1)
                            
                            # 处理相对路径
                            if pdf_url.startswith('//'):
                                pdf_url = 'https:' + pdf_url
                            elif pdf_url.startswith('/'):
                                pdf_url = mirror + pdf_url
                            elif not pdf_url.startswith('http'):
                                pdf_url = mirror + '/' + pdf_url
                            
                            # 清理 URL
                            pdf_url = pdf_url.replace(' ', '%20')
                            
                            print(f"    Found PDF URL: {pdf_url[:80]}...")
                            return pdf_url
                            
            except Exception as e:
                print(f"    Sci-Hub {mirror} error: {str(e)[:50]}")
                continue
        
        return None
    
    def download_paper(self, record, output_dir=OUTPUT_DIR):
        """下载单篇论文"""
        doi = record.doi
        pmid = record.pmid
        identifier = doi if doi else (f"PMID:{pmid}" if pmid else record.get_safe_filename())
        
        # 检查是否已下载
        if identifier in self.progress['completed']:
            print(f"  [SKIP] Already downloaded: {record.title[:50]}...")
            return True
        
        print(f"\n[DOWNLOAD] {record.title[:70]}...")
        print(f"  DOI: {doi or 'N/A'} | PMID: {pmid or 'N/A'}")
        
        filename = record.get_safe_filename()
        output_path = output_dir / f"{filename}.pdf"
        
        # 避免文件名冲突
        counter = 1
        while output_path.exists():
            output_path = output_dir / f"{filename}_{counter}.pdf"
            counter += 1
        
        # 按优先级尝试不同下载源
        download_sources = [
            ("Publisher Direct", lambda: self.try_publisher_direct(doi)),
            ("Unpaywall", lambda: self.try_unpaywall(doi)),
            ("PubMed Central", lambda: self.try_pubmed_central(pmid)),
            ("DOI Direct", lambda: self.try_doi_direct(doi)),
            ("Sci-Hub", lambda: self.try_scihub(doi)),
        ]
        
        for source_name, source_func in download_sources:
            try:
                url = source_func()
                if url:
                    print(f"  [{source_name}] {url[:70]}...")
                    success, msg = self._download_file(url, output_path)
                    if success:
                        print(f"  [SUCCESS] Downloaded from {source_name}")
                        self.progress['completed'].append(identifier)
                        self._save_progress()
                        return True
                    else:
                        print(f"  [FAILED] {source_name}: {msg}")
            except Exception as e:
                print(f"  [ERROR] {source_name}: {str(e)[:60]}")
        
        # 所有来源都失败
        print(f"  [FAILED] All sources exhausted")
        self.progress['failed'].append({
            'identifier': identifier,
            'title': record.title,
            'doi': doi,
            'pmid': pmid,
            'journal': record.journal
        })
        self._save_progress()
        return False


# ============ 主程序 ============

def main():
    """主程序"""
    
    # 使用默认文件路径，也可通过命令行覆盖
    input_file = DEFAULT_INPUT_FILE
    
    if len(sys.argv) > 1 and not sys.argv[1].isdigit():
        input_file = sys.argv[1]
    
    start_idx = int(sys.argv[1]) if len(sys.argv) > 1 and sys.argv[1].isdigit() else 0
    end_idx = int(sys.argv[2]) if len(sys.argv) > 2 else None
    
    # 解析文件
    print(f"="*60)
    print(f"Web of Science Paper Downloader v2")
    print(f"="*60)
    print(f"Input file: {input_file}")
    print(f"Output directory: {OUTPUT_DIR}")
    print(f"="*60)
    
    if not os.path.exists(input_file):
        print(f"ERROR: File not found: {input_file}")
        sys.exit(1)
    
    print(f"\nParsing records...")
    records = parse_wos_file(input_file)
    print(f"Found {len(records)} records")
    
    if not records:
        print("ERROR: No records found. Check file format.")
        return
    
    # 显示前几条记录信息（用于调试）
    print(f"\nFirst 3 records:")
    for i, r in enumerate(records[:3]):
        print(f"  {i+1}. {r.title[:60]}...")
        print(f"      DOI: {r.doi or 'N/A'} | Year: {r.year}")
    
    # 切片
    records = records[start_idx:end_idx] if end_idx else records[start_idx:]
    print(f"\nProcessing records {start_idx} to {start_idx + len(records) - 1}")
    
    # 统计信息
    with_doi = sum(1 for r in records if r.doi)
    with_pmid = sum(1 for r in records if r.pmid)
    print(f"Records with DOI: {with_doi}/{len(records)}")
    print(f"Records with PMID: {with_pmid}/{len(records)}")
    
    # 开始下载
    print(f"\n{'='*60}")
    print(f"Starting downloads...")
    print(f"{'='*60}")
    
    downloader = PaperDownloader()
    success_count = 0
    fail_count = 0
    
    for i, record in enumerate(records):
        print(f"\n[{i+1}/{len(records)}] ", end="")
        if downloader.download_paper(record):
            success_count += 1
        else:
            fail_count += 1
        
        # 延迟
        if i < len(records) - 1:
            time.sleep(DOWNLOAD_DELAY)
    
    # 报告
    print(f"\n\n{'='*60}")
    print(f"Download Summary")
    print(f"{'='*60}")
    print(f"Success: {success_count}")
    print(f"Failed:  {fail_count}")
    print(f"Total:   {len(records)}")
    print(f"Rate:    {success_count/len(records)*100:.1f}%")
    
    # 保存失败列表
    if downloader.progress['failed']:
        failed_file = OUTPUT_DIR / "failed_downloads.json"
        with open(failed_file, 'w', encoding='utf-8') as f:
            json.dump(downloader.progress['failed'], f, indent=2, ensure_ascii=False)
        print(f"\nFailed downloads saved to: {failed_file}")


if __name__ == "__main__":
    main()
