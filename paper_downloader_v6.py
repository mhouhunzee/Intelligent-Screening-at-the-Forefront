#!/usr/bin/env python3
"""
Web of Science 文献批量下载工具 v6
增强版 - 更多下载源和备用策略
"""

import re
import os
import sys
import time
import json
import random
import hashlib
from pathlib import Path
from urllib.parse import quote, urlparse
from concurrent.futures import ThreadPoolExecutor, as_completed
import threading

try:
    import requests
    from requests.adapters import HTTPAdapter
    from urllib3.util.retry import Retry
    import urllib3
    urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)
except ImportError:
    print("ERROR: Need to install requests")
    print("Run: pip install requests")
    sys.exit(1)

# ============ Configuration ============

OUTPUT_DIR = Path(r"C:\Users\44199\Downloads\papers")
OUTPUT_DIR.mkdir(exist_ok=True)

FAILED_LOG = Path(r"C:\Users\44199\Downloads\failed_dois_v6.txt")
SUCCESS_LOG = Path(r"C:\Users\44199\Downloads\success_dois_v6.txt")

DEFAULT_INPUT_FILE = r"C:\Users\44199\Downloads\savedrecs.txt"

MAX_WORKERS = 2
DOWNLOAD_DELAY_MIN = 3
DOWNLOAD_DELAY_MAX = 8
MAX_RETRIES = 3

# 代理设置
PROXY = None

# ============ Headers ============

def get_headers(referer=None):
    headers = {
        'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36',
        'Accept': 'text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8',
        'Accept-Language': 'en-US,en;q=0.9',
        'Accept-Encoding': 'gzip, deflate',
        'Connection': 'keep-alive',
    }
    if referer:
        headers['Referer'] = referer
    return headers


# ============ Parse WOS Records ============

class WOSRecord:
    def __init__(self, raw_text):
        self.raw = raw_text
        self.fields = self._parse()
    
    def _parse(self):
        fields = {}
        lines = self.raw.strip().split('\n')
        current_field = None
        current_value = []
        
        for line in lines:
            if len(line) >= 2 and line[:2].isalpha() and line[:2].isupper():
                if len(line) == 2 or line[2] == ' ':
                    if current_field:
                        fields[current_field] = '\n'.join(current_value).strip()
                    current_field = line[:2]
                    current_value = [line[3:] if len(line) > 3 else '']
                    continue
            
            if current_field is not None:
                current_value.append(line)
        
        if current_field:
            fields[current_field] = '\n'.join(current_value).strip()
        
        return fields
    
    @property
    def doi(self):
        doi = self.fields.get('DI', '').strip()
        doi = doi.replace('https://doi.org/', '').replace('http://doi.org/', '')
        return doi
    
    @property
    def pmid(self):
        return self.fields.get('PM', '').strip()
    
    @property
    def title(self):
        return self.fields.get('TI', 'Unknown').replace('\n', ' ')


def parse_wos_file(filepath):
    with open(filepath, 'r', encoding='utf-8-sig', errors='ignore') as f:
        content = f.read()
    
    records = []
    pattern = r'PT\s+([A-Z])\s+(.*?)(?=\nER\s*\n|\Z)'
    matches = re.findall(pattern, content, re.DOTALL)
    
    for match in matches:
        record_text = f"PT {match[0]}\n{match[1]}\nER"
        records.append(WOSRecord(record_text))
    
    return records


# ============ Downloader ============

class PaperDownloader:
    def __init__(self):
        self.session = self._create_session()
        self.lock = threading.Lock()
        self.stats = {'success': 0, 'failed': 0, 'skipped': 0}
    
    def _create_session(self):
        session = requests.Session()
        retry = Retry(total=MAX_RETRIES, backoff_factor=2, status_forcelist=[429, 500, 502, 503, 504])
        adapter = HTTPAdapter(max_retries=retry, pool_connections=10, pool_maxsize=10)
        session.mount("http://", adapter)
        session.mount("https://", adapter)
        return session
    
    def _random_delay(self):
        time.sleep(random.uniform(DOWNLOAD_DELAY_MIN, DOWNLOAD_DELAY_MAX))
    
    def _is_valid_pdf(self, content):
        if not content or len(content) < 1000:
            return False
        if content[:4] == b'%PDF':
            return True
        if b'%PDF' in content[:1000] and len(content) > 10000:
            return True
        try:
            text = content[:2000].decode('utf-8', errors='ignore').lower()
            if '<html' in text or 'captcha' in text or 'cloudflare' in text:
                return False
        except:
            pass
        return len(content) > 50000
    
    def _download_file(self, url, output_path, referer=None, timeout=45):
        try:
            headers = get_headers(referer)
            
            response = self.session.get(
                url, headers=headers, proxies=PROXY, verify=False,
                timeout=timeout, allow_redirects=True, stream=True
            )
            
            if response.status_code != 200:
                return False, f"HTTP {response.status_code}"
            
            content = b''
            for chunk in response.iter_content(chunk_size=65536):
                if chunk:
                    content += chunk
            
            if self._is_valid_pdf(content):
                with open(output_path, 'wb') as f:
                    f.write(content)
                return True, f"{len(content)} bytes"
            else:
                return False, "Not valid PDF"
                
        except Exception as e:
            return False, str(e)[:80]
    
    def try_publisher_direct(self, doi):
        """Try publisher direct download"""
        if not doi:
            return None, None
        
        patterns = [
            # MDPI
            (r'10\.3390/(.+)', lambda m: (
                f"https://www.mdpi.com/{m.group(1).replace('/', '-')}/pdf",
                f"https://www.mdpi.com/{m.group(1).replace('/', '-')}"
            )),
            # PLOS
            (r'10\.1371/journal\.pone\.(.+)', lambda m: (
                f"https://journals.plos.org/plosone/article/file?id=10.1371/journal.pone.{m.group(1)}&type=printable",
                None
            )),
            # Frontiers
            (r'10\.3389/(.+)', lambda m: (
                f"https://www.frontiersin.org/articles/{m.group(0)}/pdf",
                f"https://www.frontiersin.org/articles/{m.group(0)}"
            )),
            # Hindawi
            (r'10\.1155/(\d+)/(\d+)', lambda m: (
                f"https://downloads.hindawi.com/journals/{m.group(1)}/{m.group(2)}.pdf",
                None
            )),
            # Springer/BMC
            (r'10\.1186/(.+)', lambda m: (
                f"https://link.springer.com/content/pdf/10.1186/{m.group(1)}.pdf",
                None
            )),
            # Nature
            (r'10\.1038/(.+)', lambda m: (
                f"https://www.nature.com/articles/{m.group(1)}.pdf",
                None
            )),
            # PeerJ
            (r'10\.7717/peerj\.(\d+)', lambda m: (
                f"https://peerj.com/articles/{m.group(1)}.pdf",
                None
            )),
            # eLife
            (r'10\.7554/eLife\.(\d+)', lambda m: (
                f"https://elifesciences.org/articles/{m.group(1)}.pdf",
                None
            )),
            # ACS
            (r'10\.1021/(.+)', lambda m: (
                f"https://pubs.acs.org/doi/pdf/10.1021/{m.group(1)}",
                None
            )),
            # Wiley
            (r'10\.1002/(.+)', lambda m: (
                f"https://onlinelibrary.wiley.com/doi/pdfdirect/10.1002/{m.group(1)}",
                None
            )),
            # Oxford
            (r'10\.1093/(.+)', lambda m: (
                f"https://academic.oup.com/download.aspx?filename={quote(m.group(0))}",
                None
            )),
        ]
        
        for pattern, builder in patterns:
            match = re.match(pattern, doi)
            if match:
                try:
                    result = builder(match)
                    if isinstance(result, tuple):
                        return result
                    return result, None
                except:
                    pass
        
        return None, None
    
    def try_unpaywall(self, doi):
        """Try Unpaywall API"""
        if not doi:
            return None, None
        
        try:
            url = f"https://api.unpaywall.org/v2/{quote(doi, safe='')}?email=user@example.com"
            response = self.session.get(url, headers=get_headers(), proxies=PROXY, verify=False, timeout=15)
            
            if response.status_code == 200:
                data = response.json()
                if data.get('is_oa'):
                    locations = [data.get('best_oa_location')] + (data.get('oa_locations') or [])
                    for loc in locations:
                        if loc:
                            pdf_url = loc.get('url_for_pdf')
                            if pdf_url:
                                return pdf_url, loc.get('url_for_landing_page')
        except:
            pass
        return None, None
    
    def try_scihub(self, doi):
        """Try Sci-Hub with multiple mirrors"""
        if not doi:
            return None, None
        
        # Updated Sci-Hub mirrors (2024)
        mirrors = [
            "https://sci-hub.se",
            "https://sci-hub.st",
            "https://sci-hub.ru",
            "https://sci-hub.wf",
            "https://sci-hub.ren",
            "https://sci-hub.mksa.top",
            "https://sci-hub.hkvisa.net",
            "https://sci-hub.shop",
            "https://sci-hub.tw",
            "https://sci-hub.yncjkj.com",
        ]
        
        random.shuffle(mirrors)
        
        for mirror in mirrors:
            try:
                # Try different URL formats
                urls = [
                    f"{mirror}/{doi}",
                    f"{mirror}/doi/{doi}",
                    f"{mirror}/10.{doi.split('/10.', 1)[-1] if '/10.' in doi else doi}",
                ]
                
                for scihub_url in urls:
                    response = self.session.get(
                        scihub_url, headers=get_headers(), proxies=PROXY,
                        verify=False, timeout=25, allow_redirects=True
                    )
                    
                    if response.status_code != 200:
                        continue
                    
                    html = response.text
                    
                    # Check if blocked
                    if any(x in html.lower() for x in ['captcha', 'cloudflare', 'blocked', 'banned', '403']):
                        continue
                    
                    # Find PDF link
                    patterns = [
                        r'<iframe[^>]+src=["\']([^"\']+)["\'][^>]*id=["\']pdf["\']',
                        r'<iframe[^>]+id=["\']pdf["\'][^>]*src=["\']([^"\']+)["\']',
                        r'<iframe[^>]+src=["\']([^"\']+\.pdf[^"\']*)["\']',
                        r'<embed[^>]+src=["\']([^"\']+)["\']',
                        r'location\.href\s*=\s*["\']([^"\']+)["\']',
                        r'<button[^>]+onclick=["\'][^"\']*location\.href=["\']([^"\']+)["\']',
                        r'href=["\']([^"\']+\.pdf[^"\']*)["\'][^>]*download',
                        r'src=["\']([^"\']+\.pdf[^"\']*)["\']',
                        r'https?://[^\s"\'<>]+\.pdf',
                    ]
                    
                    for pattern in patterns:
                        matches = re.findall(pattern, html, re.IGNORECASE)
                        for pdf_url in matches:
                            if not pdf_url or '.pdf' not in pdf_url.lower():
                                continue
                            
                            # Handle relative URLs
                            if pdf_url.startswith('//'):
                                pdf_url = 'https:' + pdf_url
                            elif pdf_url.startswith('/'):
                                pdf_url = mirror + pdf_url
                            elif not pdf_url.startswith('http'):
                                pdf_url = mirror + '/' + pdf_url
                            
                            pdf_url = pdf_url.replace(' ', '%20')
                            return pdf_url, scihub_url
                            
            except Exception as e:
                continue
        
        return None, None
    
    def download_paper(self, record):
        """Download paper with multiple strategies"""
        doi = record.doi
        identifier = doi if doi else record.title[:50]
        
        # Check if already exists
        safe_name = hashlib.md5(identifier.encode()).hexdigest()[:16]
        output_path = OUTPUT_DIR / f"{safe_name}.pdf"
        
        if output_path.exists():
            self.stats['skipped'] += 1
            return True, "Already exists"
        
        sources = [
            ("Publisher", lambda: self.try_publisher_direct(doi)),
            ("Unpaywall", lambda: self.try_unpaywall(doi)),
            ("Sci-Hub", lambda: self.try_scihub(doi)),
        ]
        
        last_error = "Unknown error"
        
        for source_name, source_func in sources:
            try:
                result = source_func()
                if isinstance(result, tuple):
                    url, referer = result
                else:
                    url, referer = result, None
                
                if not url:
                    continue
                
                self._random_delay()
                
                success, msg = self._download_file(url, str(output_path), referer)
                
                if success:
                    self.stats['success'] += 1
                    # Save success log
                    with self.lock:
                        with open(SUCCESS_LOG, 'a', encoding='utf-8') as f:
                            f.write(f"{doi}\n")
                    return True, f"{source_name}: {msg}"
                else:
                    last_error = f"{source_name}: {msg}"
                    
            except Exception as e:
                last_error = f"{source_name}: {str(e)[:50]}"
        
        self.stats['failed'] += 1
        return False, last_error


# ============ Main ============

def download_worker(args):
    idx, total, record, downloader = args
    
    doi_display = record.doi[:40] + "..." if record.doi and len(record.doi) > 40 else (record.doi or "N/A")
    title_display = record.title[:50] + "..." if len(record.title) > 50 else record.title
    
    print(f"\n[{idx+1:3d}/{total}] [START] {title_display}")
    print(f"          DOI: {doi_display}")
    
    try:
        success, msg = downloader.download_paper(record)
        
        if success:
            if msg == "Already exists":
                status = "[SKIP]"
            else:
                status = "[OK]"
        else:
            status = "[FAIL]"
        
        print(f"[{idx+1:3d}/{total}] {status} {title_display}")
        print(f"          Result: {msg}")
        
        # Save failed DOI immediately
        if not success and msg != "Already exists":
            with open(FAILED_LOG, 'a', encoding='utf-8') as f:
                f.write(f"[{time.strftime('%Y-%m-%d %H:%M:%S')}]\n")
                f.write(f"DOI: {record.doi}\n")
                f.write(f"Title: {record.title}\n")
                f.write(f"Reason: {msg}\n")
                f.write("-" * 70 + "\n\n")
        
    except Exception as e:
        error_msg = str(e)[:80]
        print(f"[{idx+1:3d}/{total}] [ERROR] {title_display}")
        print(f"          Error: {error_msg}")
        
        # Save error
        with open(FAILED_LOG, 'a', encoding='utf-8') as f:
            f.write(f"[{time.strftime('%Y-%m-%d %H:%M:%S')}]\n")
            f.write(f"DOI: {record.doi}\n")
            f.write(f"Title: {record.title}\n")
            f.write(f"Reason: Exception: {error_msg}\n")
            f.write("-" * 70 + "\n\n")


def main():
    input_file = DEFAULT_INPUT_FILE
    
    if len(sys.argv) > 1:
        input_file = sys.argv[1]
    
    start_idx = int(sys.argv[2]) if len(sys.argv) > 2 and sys.argv[2].isdigit() else 0
    end_idx = int(sys.argv[3]) if len(sys.argv) > 3 else None
    
    print("=" * 70)
    print("Web of Science Paper Downloader v6 (Enhanced)")
    print("=" * 70)
    print(f"Input: {input_file}")
    print(f"Output: {OUTPUT_DIR}")
    print(f"Failed log: {FAILED_LOG}")
    print("=" * 70)
    
    if not os.path.exists(input_file):
        print(f"ERROR: File not found: {input_file}")
        sys.exit(1)
    
    # Init log files
    with open(FAILED_LOG, 'w', encoding='utf-8') as f:
        f.write(f"# Failed DOIs\n# Generated: {time.strftime('%Y-%m-%d %H:%M:%S')}\n")
        f.write("=" * 70 + "\n\n")
    
    with open(SUCCESS_LOG, 'w', encoding='utf-8') as f:
        f.write(f"# Successful downloads\n# Generated: {time.strftime('%Y-%m-%d %H:%M:%S')}\n")
        f.write("=" * 70 + "\n\n")
    
    # Parse records
    print("\nParsing records...")
    records = parse_wos_file(input_file)
    print(f"Found {len(records)} records")
    
    if not records:
        print("ERROR: No records found.")
        return
    
    records = records[start_idx:end_idx] if end_idx else records[start_idx:]
    print(f"Processing {len(records)} records ({start_idx} to {start_idx + len(records) - 1})")
    
    # Start download
    print(f"\n{'='*70}")
    print("Starting downloads...")
    print(f"{'='*70}\n")
    
    downloader = PaperDownloader()
    
    with ThreadPoolExecutor(max_workers=MAX_WORKERS) as executor:
        tasks = [(i, len(records), record, downloader) for i, record in enumerate(records)]
        list(executor.map(download_worker, tasks))
    
    # Summary
    print(f"\n{'='*70}")
    print("Download complete!")
    print(f"{'='*70}")
    print(f"\nStatistics:")
    print(f"  Total: {len(records)}")
    print(f"  Success: {downloader.stats['success']}")
    print(f"  Skipped: {downloader.stats['skipped']}")
    print(f"  Failed: {downloader.stats['failed']}")
    print(f"  Success rate: {(downloader.stats['success'] + downloader.stats['skipped']) / len(records) * 100:.1f}%")
    
    print(f"\nFiles:")
    print(f"  PDFs: {OUTPUT_DIR}")
    print(f"  Failed: {FAILED_LOG}")
    print(f"  Success: {SUCCESS_LOG}")


if __name__ == "__main__":
    main()
