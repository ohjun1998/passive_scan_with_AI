#!/usr/bin/env python3
import os
import re
import json
import posixpath
import sqlite3
import shutil
import asyncio
import time
from collections import Counter
from itertools import groupby
from datetime import datetime
from filecmp import cmp as same_file_content
from pathlib import Path
from report_privacy import ShareRedactor
from report_dashboard import generate_dashboard, is_http_status, read_feature_walk
from report_observations import compare_url_statuses, coverage, load_baseline
from request_load import build_request_load
from review_evidence import KEYWORDS, RISK_SHEET, evidence_label
from urllib.parse import urlparse, parse_qsl
from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill, Alignment, Border, Side
from openpyxl.utils import get_column_letter

# === DuckDuckGo Dorking 모듈 라이브러리 교체 완료 ===
try:
    from duckduckgo_search import DDGS
    HAS_DDG_SEARCH = True
except ImportError:
    HAS_DDG_SEARCH = False

def escape_formula(value):
    if isinstance(value, str) and value.startswith(('=', '+', '-', '@')): return "'" + value
    return value

def probe_state(url, statuses, unsafe_words, static_extensions):
    recorded = statuses.get(url, "NotProbed")
    if is_http_status(recorded) or recorded in ("TransportError", "ProbeError"):
        return recorded
    if any(word in url.lower() for word in unsafe_words):
        return "Skipped(위험)"
    if urlparse(url).path.lower().endswith(static_extensions):
        return "Static(생략)"
    return recorded

def make_absolute(url, domain):
    if url.startswith('http://') or url.startswith('https://'): return url
    elif url.startswith('//'): return f"https:{url}"
    elif url.startswith('/'): return f"https://{domain}{url}"
    else: return f"https://{domain}/{url}"

def get_status_color(status):
    status_str = str(status)
    if status_str.startswith('2'): return '28A745'
    if status_str.startswith('3'): return '17A2B8'
    if status_str.startswith('4'): return 'FD7E14'
    if status_str.startswith('5'): return 'DC3545'
    if 'Static' in status_str: return 'A8B8D0'
    if 'Skipped' in status_str: return 'E83E8C' 
    if 'Legacy' in status_str: return '6C757D'
    return '6C757D'

def get_status_priority(status):
    s = str(status)
    if s.startswith('2'): return 1
    if s.startswith('5'): return 2
    if s in ['401', '403']: return 3
    if s.startswith('3'): return 4
    if s.startswith('4'): return 5
    return 6

def get_safe_domain(target):
    return "wild_" + target[2:] if target.startswith('*.') else target

def normalize_dynamic_path(path):
    p = re.sub(r'[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}', '{UUID}', path)
    p = re.sub(r'\b\d{3,}\b', '{ID}', p)
    p = re.sub(r'\b[a-zA-Z0-9]{10,}\b', '{HASH}', p)
    return p

# === [업그레이드된] 엔드포인트 5가지 기능 분류 로직 ===
def get_function_category(url):
    url_lower = url.lower()
    parsed = urlparse(url_lower)
    path = parsed.path
    query = parsed.query

    # 1순위: 관리자/내부망(Admin/internal) - 국내 실정(bo, cms) 및 인프라 반영
    if any(kw in path for kw in ['/admin', '/internal', '/manage', '/bo', '/backoffice', '/cms', '/system', '/dashboard', '/console', '/debug', '/test', '/api-docs', '/swagger']):
        return "🛠️ 관리자/내부(Admin)"
        
    # 2순위: 인증(Auth) - 최신 인증(토큰, MFA) 방식 반영
    if any(kw in path or kw in query for kw in ['login', 'register', 'reset-password', 'verify', 'oauth', 'sso', 'session', 'signin', 'signup', 'auth', 'token', 'mfa', 'otp', '2fa', 'password', 'pwd', 'recover', 'saml']):
        return "🔑 인증(Auth)"
        
    # 3순위: 자금/결제(Money) - 포인트, 마일리지 등 비즈니스 로직 취약점 타겟 반영
    if any(kw in path or kw in query for kw in ['transfer', 'checkout', 'refund', 'coupon', 'invoice', 'withdraw', 'payment', 'pay', 'billing', 'point', 'mileage', 'cart', 'wallet', 'balance', 'transaction']):
        return "💸 자금/결제(Money)"
        
    # 4순위: 파일 처리(File handling) - LFI/SSRF 유발 경로 반영
    if any(kw in path or kw in query for kw in ['upload', 'download', 'export', 'import', 'avatar', 'file', 'attachment', 'document', 'pdf', 'csv', 'excel', 'report', 'load', 'read']):
        return "📁 파일 처리(File)"
        
    # 5순위: 객체 접근(Object access) - 국내 개발 문화(idx, seq, no) 반영
    query_dict = dict(parse_qsl(query, keep_blank_values=True))
    query_keys = [k.lower() for k in query_dict.keys()]
    if any(kw in key for key in query_keys for kw in ['id', 'no', 'num', 'seq', 'idx', 'key', 'uuid']):
        return "📦 객체 접근(Object)"
        
    return "기타(Others)"

def get_function_priority(cat):
    if cat == "🛠️ 관리자/내부(Admin)": return 1
    if cat == "💸 자금/결제(Money)": return 2
    if cat == "🔑 인증(Auth)": return 3
    if cat == "📁 파일 처리(File)": return 4
    if cat == "📦 객체 접근(Object)": return 5
    return 6
# =======================================================

regex_sensitive_exts = re.compile(r'\.(env|bak|swp|old|sql|sqlite|db|dump|log|config|properties|yml|yaml|ini)$', re.IGNORECASE)
regex_sensitive_paths = re.compile(r'/(admin|administrator|wp-admin|manage|phpmyadmin|server-status|server-info|actuator|swagger-ui|graphql)($|/)', re.IGNORECASE)
regex_credential_params = re.compile(r'(?:\?|&)(api_?key|token|jwt|auth|secret|password|pwd|access_?token)=([a-zA-Z0-9\-_\.]{8,})', re.IGNORECASE)
regex_infra_paths = re.compile(r'/\.(git|svn|hg|aws|ssh|docker)($|/)', re.IGNORECASE)

async def fetch_wayback_first_seen(session, subdomain):
    url = f"https://web.archive.org/cdx/search/cdx?url={subdomain}/*&limit=1&fl=timestamp&output=json"
    headers = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) PassiveRecon/1.0"}
    for attempt in range(3):
        try:
            async with session.get(url, headers=headers, timeout=10) as response:
                if response.status == 200:
                    data = await response.json()
                    if len(data) > 1 and len(data[1]) > 0:
                        ts = data[1][0]
                        return f"{ts[:4]}-{ts[4:6]}-{ts[6:8]}"
                    else: return "기록 없음"
                elif response.status in [429, 503]:
                    await asyncio.sleep(2)
                    continue
                else: break
        except Exception: await asyncio.sleep(1)
    return "기록 없음"

async def fetch_subdomain_status(session, subdomain):
    try:
        async with session.get(f"https://{subdomain}", timeout=5, allow_redirects=False) as resp: return str(resp.status)
    except Exception:
        try:
            async with session.get(f"http://{subdomain}", timeout=5, allow_redirects=False) as resp: return str(resp.status)
        except Exception: return "Dead"

async def analyze_subdomain(session, subdomain):
    wb_task = asyncio.create_task(fetch_wayback_first_seen(session, subdomain))
    wb_date = await wb_task
    return subdomain, wb_date, "NotProbed"

async def analyze_all_subdomains(subdomains):
    import aiohttp

    results = {}
    connector = aiohttp.TCPConnector(limit=20)
    async with aiohttp.ClientSession(connector=connector) as session:
        tasks = []
        for sub in subdomains:
            tasks.append(analyze_subdomain(session, sub))
            if len(tasks) >= 20:
                batch_results = await asyncio.gather(*tasks)
                for sub, wb_date, status in batch_results: results[sub] = {"wayback": wb_date, "status": status}
                tasks = []
                await asyncio.sleep(1) 
        if tasks:
            batch_results = await asyncio.gather(*tasks)
            for sub, wb_date, status in batch_results: results[sub] = {"wayback": wb_date, "status": status}
    return results

def run_duckduckgo_dorking(targets):
    if not HAS_DDG_SEARCH:
        print("[-] duckduckgo-search 패키지가 없어 Dorking을 건너뜁니다.")
        return []

    print(f"\n[*] 🦆 DuckDuckGo Dorking OSINT 엔진 가동 (대상: {len(targets)}개)")
    results = []
    for raw_target in targets:
        base_domain = raw_target[2:] if raw_target.startswith('*.') else raw_target
        dorks = [
            f'site:{base_domain} ext:log OR ext:env OR ext:bak OR ext:sql OR ext:db',
            f'site:{base_domain} inurl:admin OR inurl:swagger OR inurl:api_key OR inurl:graphql',
            f'site:{base_domain} intitle:"index of"'
        ]
        for dork in dorks:
            print(f"  [+] 검색 중: {dork}")
            try:
                with DDGS() as ddgs:
                    for r in ddgs.text(dork, max_results=10):
                        url = r.get('href')
                        if not url: continue
                        
                        risk = "Low"
                        if any(x in url.lower() for x in ['.log', '.env', '.sql', '.bak', '.db']): risk = "🚨 High (민감 파일)"
                        elif "admin" in url.lower() or "swagger" in url.lower(): risk = "⚠️ Medium (관리자/API)"
                        elif "index of" in dork: risk = "⚠️ Medium (디렉토리 리스팅)"

                        results.append({"target": base_domain, "dork": dork, "url": url, "risk": risk})
            except Exception as e:
                print(f"  [-] DuckDuckGo 검색 에러: {e}")
                time.sleep(2) 
                continue 
            time.sleep(3)
    return results

def read_crawl_features(results, targets):
    """Join only this run's scoped Katana shards, including partial and empty collections."""
    pages = []
    limits = Counter()
    missing = partial = 0
    for target in sorted(set(targets)):
        prefix = get_safe_domain(target)
        url_files = sorted(results.glob(prefix + "_katana_[0-9][0-9].txt"))
        if not url_files:
            missing += 1
        for url_file in url_files:
            group = url_file.stem.rsplit("_", 1)[1]
            sidecar = results / f"{prefix}_features_{group}.json"
            try:
                shard = json.loads(sidecar.read_text(encoding="utf-8"))
                if (not isinstance(shard, dict) or shard.get("version") != 1
                        or not isinstance(shard.get("pages"), list)
                        or not isinstance(shard.get("limitations"), dict)):
                    raise ValueError("invalid feature inventory")
            except (OSError, ValueError, RecursionError):
                missing += 1
                continue
            if sidecar.with_suffix(".json.partial").exists():
                partial += 1
            for name, value in shard["limitations"].items():
                if name in ("pagesTruncated", "featuresTruncated", "observationsTruncated", "bodiesTruncated"):
                    limits[name] |= int(value is True)
                elif name == "malformedRecords" and type(value) is int and value > 0:
                    limits[name] += value
            for page in shard["pages"]:
                if (not isinstance(page, dict) or not isinstance(page.get("url"), str)
                        or not isinstance(page.get("features"), list)
                        or any(not isinstance(f, dict) for f in page["features"])):
                    limits["malformedRecords"] += 1
                    continue
                try:
                    host = urlparse(page["url"]).hostname
                except ValueError:
                    host = None
                if not host or not (host == target or target.startswith("*.") and host.endswith(target[1:])):
                    continue
                if len(pages) >= 1000:
                    limits["pagesTruncated"] = 1
                    break
                pages.append(page)
    return {"pages": pages, "limitations": dict(limits), "missingInputs": missing, "partialInputs": partial}


def build_advanced_excel_report(*, include_excel=True, offline=False, workspace=Path("."), output_dir=Path("reports"),
                                feature_walk_path=None, feature_discovery=None, load_mode=None,
                                load_screenshots=None, load_workers=None, external_verification=None):
    print("[+] 초고속 SQLite DB 기반 차분 분석 엔진 가동 중...", flush=True)

    targets = []
    if (workspace / "targets.txt").is_file():
        with (workspace / "targets.txt").open(encoding="utf-8-sig") as f:
            targets = [line.strip() for line in f if line.strip() and not line.strip().startswith('#')]
    feature_walk = read_feature_walk(feature_walk_path, targets) if feature_walk_path is not None else None

    output_dir.mkdir(parents=True, exist_ok=True)
    db_path = output_dir / "recon_history.db"
    previous_dir = workspace / "previous_report"
    baseline = load_baseline(previous_dir, targets, load_mode)
    baseline_state, prior = baseline
    compared = baseline_state == "compared"
    baseline_label = {
        "unavailable": "기준선 · 이전 보고서 없음",
        "incompatible": "기준선 · 범위 또는 모드 불일치",
        "unreadable": "기준선 · 이전 보고서 읽기 실패",
        "restore_failed": "기준선 · 이전 보고서 복원 실패",
    }.get(baseline_state, "기준선")
    prev_db_path = previous_dir / "recon_history.db"

    if prev_db_path.is_file() and prev_db_path.resolve() != db_path.resolve():
        shutil.copy(prev_db_path, db_path)

    conn = sqlite3.connect(db_path)
    cursor = conn.cursor()
    cursor.execute("CREATE TABLE IF NOT EXISTS master_urls (url TEXT PRIMARY KEY)")
    cursor.execute("CREATE TABLE IF NOT EXISTS downloaded_js (url TEXT PRIMARY KEY)")
    cursor.execute("CREATE TABLE IF NOT EXISTS historical_subdomains (subdomain TEXT PRIMARY KEY)")
    cursor.execute("CREATE TABLE IF NOT EXISTS endpoint_reviews (url TEXT PRIMARY KEY, status TEXT NOT NULL DEFAULT 'unreviewed', owner TEXT NOT NULL DEFAULT '', note TEXT NOT NULL DEFAULT '')")
    cursor.execute("CREATE TABLE IF NOT EXISTS probe_history (url TEXT PRIMARY KEY, status TEXT NOT NULL, last_seen TEXT NOT NULL)")
    cursor.execute('''CREATE TABLE IF NOT EXISTS target_stats (
        target TEXT PRIMARY KEY, passive_tot INTEGER DEFAULT 0, jsluice_tot INTEGER DEFAULT 0, katana_tot INTEGER DEFAULT 0 
    )''')
    conn.commit()

    cursor.execute("SELECT target FROM target_stats")
    db_targets = [row[0] for row in cursor.fetchall()]
    all_targets = sorted(set(targets or db_targets))

    target_map = {get_safe_domain(t): t for t in all_targets}
    matrix_data = {raw_target: {} for raw_target in all_targets}

    junk_extensions = ('.png', '.jpg', '.jpeg', '.gif', '.svg', '.css', '.woff', '.woff2', '.ico', '.eot', '.ttf', '.mp4')
    blacklist_words = ['logout', 'signout', 'delete', 'remove', 'revoke', 'destroy']
    high_value_kw = KEYWORDS

    js_url_converter = {}
    for mf in [*workspace.glob("results/*_js_mapping_*.txt"), *workspace.glob("results/*_js_mapping.txt")]:
        try:
            with open(mf, 'r', encoding='utf-8', errors='ignore') as f:
                for line in f:
                    if '\t' in line:
                        s, o = line.strip().split('\t', 1)
                        js_url_converter[s] = o
        except: pass

    all_today_raw_urls = []
    temp_file_records = []

    for file_path in workspace.glob("results/*.*"):
        filename = os.path.basename(file_path).lower()
        match = re.match(r'^(.*)_(linkfinder|gau|waybackurls|katana)(?:_[0-9]{2})?\.txt$', filename)
        if not match: continue

        safe_domain = match.group(1)
        if safe_domain not in target_map: continue

        raw_target = target_map[safe_domain]
        is_wildcard = raw_target.startswith('*.')
        base_domain = raw_target[2:] if is_wildcard else raw_target

        if 'linkfinder' in filename or 'jsluice' in filename: source_tool = 'LinkFinder'
        elif 'waybackurls' in filename: source_tool = 'Waybackurls'
        elif 'gau' in filename: source_tool = 'GAU'
        elif 'katana' in filename: source_tool = 'Katana'
        else: continue

        try:
            with open(file_path, 'r', encoding='utf-8-sig', errors='ignore') as f:
                for line in f:
                    line_str = line.strip()
                    if not line_str or line_str.startswith('#'): continue
                    line_str = re.sub(r'[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f]', '', line_str)
                    if not line_str: continue

                    if '\t' in line_str: js_file, raw_url = line_str.split('\t', 1)
                    else: js_file, raw_url = "Passive Archive", line_str

                    if js_file in js_url_converter: js_file = js_url_converter[js_file]

                    abs_url = make_absolute(raw_url, base_domain)
                    parsed_netloc = urlparse(abs_url).hostname or ""

                    if is_wildcard:
                        if not (parsed_netloc == base_domain or parsed_netloc.endswith('.' + base_domain)): continue
                    else:
                        if parsed_netloc != base_domain: continue

                    if urlparse(abs_url).path.lower().endswith(junk_extensions): continue

                    all_today_raw_urls.append(abs_url)
                    temp_file_records.append((raw_target, abs_url, source_tool, js_file))
        except: pass

    existing_urls_cache = set()
    all_today_raw_urls = sorted(set(all_today_raw_urls))
    prior_status, excluded_urls = compare_url_statuses(prior, all_today_raw_urls) if compared else ({}, set())

    for idx in range(0, len(all_today_raw_urls), 500):
        chunk = all_today_raw_urls[idx:idx+500]
        placeholders = ",".join(["?"] * len(chunk))
        cursor.execute(f"SELECT url FROM master_urls WHERE url IN ({placeholders})", chunk)
        for row in cursor.fetchall(): existing_urls_cache.add(row[0])

    for raw_target, abs_url, source_tool, js_file in temp_file_records:
        parsed_for_sig = urlparse(abs_url)
        query_keys = tuple(sorted([k for k, v in parse_qsl(parsed_for_sig.query, keep_blank_values=True)]))
        norm_path = normalize_dynamic_path(parsed_for_sig.path)
        signature = (parsed_for_sig.netloc, posixpath.dirname(norm_path), posixpath.splitext(norm_path)[1], query_keys)

        if abs_url not in matrix_data[raw_target]:
            # Keep every exact URL; signatures are for presentation only.

            is_new = compared and abs_url not in prior_status and abs_url not in excluded_urls
            if not compared:
                marker = baseline_label
            elif abs_url in excluded_urls:
                marker = "비교 제외"
            else:
                marker = "🆕 NEW" if is_new else "-"
            matrix_data[raw_target][abs_url] = {"tools": set(), "files": set(), "is_new": is_new, "marker": marker}

        matrix_data[raw_target][abs_url]["tools"].add(source_tool)
        if source_tool == 'LinkFinder':
            matrix_data[raw_target][abs_url]["files"].add(js_file)

    secret_findings = []
    for path in workspace.glob("results/*_trufflehog_*.txt"):
        with open(path, encoding='utf-8', errors='replace') as findings_file:
            for line in findings_file:
                parts = line.rstrip('\n').split('\t')
                if len(parts) == 3:
                    secret_findings.append((os.path.basename(path), js_url_converter.get(parts[0], parts[0]), parts[1], parts[2]))

    status_codes = {}
    server_info = {}
    tech_info = {}
    probe_files = sorted(workspace.glob("results/httpx_results_*.json")) + sorted(workspace.glob("strike_out/httpx_results_*.json"))
    response_counts = Counter() if probe_files else None
    seen_urls = set(all_today_raw_urls)
    for res_file in probe_files:
        try:
            # An extracted results folder may also contain a copy of the original shard.
            mirror = workspace / "results" / res_file.name
            mirrored = res_file != mirror and mirror.is_file() and same_file_content(res_file, mirror, shallow=False)
            with open(res_file, 'r', encoding='utf-8-sig', errors='ignore') as f:
                for line in f:
                    if not line.strip(): continue
                    try:
                        data = json.loads(line)
                    except ValueError:
                        response_counts = None
                        continue
                    if not isinstance(data, dict):
                        response_counts = None
                        continue
                    status = data.get("status_code")
                    if isinstance(status, str) and re.fullmatch(r"[1-5][0-9]{2}", status):
                        status = int(status)
                    url = data.get("url")
                    failed = data.get("failed") is True or bool(data.get("error"))
                    if not isinstance(url, str) or not url:
                        # Some failed httpx rows record only their exact input URL.
                        url = data.get("input")
                        if not failed or not isinstance(url, str) or url not in seen_urls:
                            continue
                    if is_http_status(status):
                        status_codes[url] = status
                        if response_counts is not None and not mirrored:
                            response_counts[str(status)] += 1
                    elif is_http_status(status_codes.get(url)):
                        # A later incomplete record does not erase a recorded response.
                        continue
                    elif failed:
                        error = str(data.get("error", ""))
                        transport_error = re.search(
                            r"timed?\s*out|timeout|dial (?:tcp|udp)|connection (?:reset|refused|aborted)|"
                            r"tls handshake|network is unreachable|no such host|temporary failure in name resolution",
                            error, flags=re.IGNORECASE)
                        if transport_error or status_codes.get(url) != "TransportError":
                            status_codes[url] = "TransportError" if transport_error else "ProbeError"
                    else:
                        status_codes.setdefault(url, "NotProbed")

                    server_info[url] = data.get('webserver', '-')
                    techs = data.get('tech')
                    if isinstance(techs, list): tech_info[url] = ", ".join(tech for tech in techs if isinstance(tech, str)) or "-"
                    else: tech_info[url] = str(techs) if techs else '-'
        except (OSError, ValueError, TypeError, AttributeError):
            # A partial observation log cannot establish a complete response distribution.
            response_counts = None

    status_changes = [(url, prior_status[url], str(status))
                      for url, status in status_codes.items()
                      if url in prior_status and is_http_status(status)
                      and re.fullmatch(r"[1-5]\d\d", str(prior_status[url])) and str(prior_status[url]) != str(status)
                      and probe_state(url, status_codes, blacklist_words, junk_extensions) == status]
    reviews = {row[0]: row[1:] for row in cursor.execute("SELECT url, status, owner, note FROM endpoint_reviews")}

    dork_results = [] if offline else run_duckduckgo_dorking(targets)

    now_str = datetime.now().strftime("%Y%m%d_%H%M")

    postman_privacy = ShareRedactor()
    postman_collection = {
        "info": {
            "name": f"🎯 Passive Recon API Collection ({now_str})",
            "description": "과거 아카이브에서 추출한 도메인별 API 및 엔드포인트 목록입니다. 인증 관련 쿼리 값은 이 내보내기 안에서만 유효한 REDACTED- 표식으로 대체됩니다.",
            "schema": "https://schema.getpostman.com/json/collection/v2.1.0/collection.json"
        },
        "item": []
    }

    wb = Workbook()
    font_header, fill_header = Font(name='Malgun Gothic', bold=True, color='FFFFFF'), PatternFill(start_color='2F3542', end_color='2F3542', fill_type='solid')
    font_data, fill_zebra = Font(name='Malgun Gothic', size=10, color='333333'), PatternFill(start_color='F8F9FA', end_color='F8F9FA', fill_type='solid')
    align_center, align_left = Alignment(horizontal='center', vertical='center'), Alignment(horizontal='left', vertical='center')
    thin_border = Border(left=Side(style="thin", color="E0E0E0"), right=Side(style="thin", color="E0E0E0"), top=Side(style="thin", color="E0E0E0"), bottom=Side(style="thin", color="E0E0E0"))

    ws_dash = wb.active
    ws_dash.title = "Summary Dashboard"

    ws_secrets = wb.create_sheet(title="🔐 Secrets (검토)")
    ws_secrets.append(["결과 파일", "JS 출처", "탐지기", "검증 상태"])
    for finding in secret_findings:
        ws_secrets.append([escape_formula(value) for value in finding])

    ws_changes = wb.create_sheet(title="🔄 Status Changes")
    ws_changes.append(["URL", "이전 상태", "현재 상태"])
    for change in status_changes:
        ws_changes.append([escape_formula(value) for value in change])

    ws_review = wb.create_sheet(title="📝 Review Queue")
    ws_review.append(["URL", "상태", "담당자", "메모"])
    for url in sorted({url for entries in matrix_data.values() for url in entries}):
        status, owner, note = reviews.get(url, ("unreviewed", "", ""))
        ws_review.append([escape_formula(url), escape_formula(status), escape_formula(owner), escape_formula(note)])

    # === [수정] 5개의 기능 분류 헤더 대시보드 반영 ===
    dash_headers = [
        "No", "타겟 도메인", "🌟 서브도메인 (누적/신규)", "📊 누적 / 🔥 신규 URL", 
        "Katana 탐지", "jsluice (누적 / 신규)", "TruffleHog 탐지",
        "웹 서버 탐지", "기술 스택 탐지",
        "🔍 OSINT Dorks", "키워드 일치 URL",
        "🔑 인증(Auth)", "📦 객체(Object)", "📁 파일(File)", "💸 자금(Money)", "🛠️ 관리자(Admin)",
        "🟢 2xx 성공", "🟠 403/401 (권한)", "🔴 500대 (에러)"
    ]
    ws_dash.append(dash_headers)
    for c in range(1, len(dash_headers) + 1): 
        ws_dash.cell(1, c).font = font_header; ws_dash.cell(1, c).fill = fill_header
        ws_dash.cell(1, c).alignment = align_center; ws_dash.cell(1, c).border = thin_border

    dash_idx = 2
    all_today_discovered_urls = []
    high_risk_records = []

    g_passive_tot = g_passive_new = 0
    g_katana_tot = 0
    g_jsluice_tot = g_jsluice_new = 0
    g_truf = g_server_tot = g_tech_tot = g_dorks = g_high_value = g_2xx = g_40x = g_50x = 0
    g_auth = g_obj = g_file = g_money = g_admin = 0 # 전체 누적 변수

    previous_subdomains = {row[0] for row in prior["assets"] if row} if compared else set()
    global_new_subdomains = set() 
    global_current_subdomains = set() 

    domain_sheets_data = []

    for raw_target, url_map in matrix_data.items():
        base_domain_for_dork = raw_target[2:] if raw_target.startswith('*.') else raw_target
        domain_dork_count = sum(1 for d in dork_results if d['target'] == base_domain_for_dork)

        cursor.execute("SELECT passive_tot FROM target_stats WHERE target = ?", (raw_target,))
        has_db = cursor.fetchone()

        if not url_map and not has_db and domain_dork_count == 0: continue

        sheet_title = re.sub(r'[\\/\?\*\:\[\]]', '_', raw_target)[:30]
        postman_folder = {"name": raw_target, "item": []}

        today_passive_count = len(url_map)
        domain_new_count = sum(1 for data in url_map.values() if data.get("is_new", False))

        domain_katana_count = sum(1 for data in url_map.values() if 'Katana' in data["tools"])
        today_jsluice_total = sum(1 for data in url_map.values() if 'LinkFinder' in data["tools"])
        jsluice_new = sum(1 for data in url_map.values() if 'LinkFinder' in data["tools"] and data.get("is_new", False))
        trufflehog_count = sum(1 for filename, _, _, _ in secret_findings if filename.startswith(get_safe_domain(raw_target) + "_"))

        cursor.execute("SELECT passive_tot, jsluice_tot, katana_tot FROM target_stats WHERE target = ?", (raw_target,))
        row = cursor.fetchone()
        if row:
            db_passive_tot, db_jsluice_tot, db_katana_tot = row
            # Cumulative DB counters use all-time first sightings, independent of the report baseline.
            new_passive_tot = db_passive_tot + sum(url not in existing_urls_cache for url in url_map)
            new_jsluice_tot = db_jsluice_tot + sum(url not in existing_urls_cache and "LinkFinder" in data["tools"]
                                                  for url, data in url_map.items())
            new_katana_tot = db_katana_tot + domain_katana_count
        else:
            new_passive_tot = today_passive_count
            new_jsluice_tot = today_jsluice_total
            new_katana_tot = domain_katana_count

        cursor.execute("INSERT OR REPLACE INTO target_stats (target, passive_tot, jsluice_tot, katana_tot) VALUES (?, ?, ?, ?)", 
                       (raw_target, new_passive_tot, new_jsluice_tot, new_katana_tot))

        count_2xx = count_40x = count_50x = domain_high_value_count = domain_server_count = domain_tech_count = 0
        count_auth = count_obj = count_file = count_money = count_admin = 0 # 도메인별 기능 카운트

        for url in url_map.keys():
            all_today_discovered_urls.append(url)
            status = str(probe_state(url, status_codes, blacklist_words, junk_extensions))
            if status.startswith('2'): count_2xx += 1
            elif status in ['401', '403']: count_40x += 1
            elif status.startswith('5'): count_50x += 1

            c_server, c_tech = server_info.get(url, '-'), tech_info.get(url, '-')
            if c_server != '-': domain_server_count += 1
            if c_tech != '-': domain_tech_count += 1

            combined_context = f"{url} {c_server} {c_tech}".lower()
            detected_kw = [kw for kw in high_value_kw if kw in combined_context]
            if detected_kw and not any(b in url.lower() for b in blacklist_words):
                domain_high_value_count += 1
            
            # --- 기능별 개수 누적 ---
            f_cat = get_function_category(url)
            if f_cat == "🔑 인증(Auth)": count_auth += 1
            elif f_cat == "📦 객체 접근(Object)": count_obj += 1
            elif f_cat == "📁 파일 처리(File)": count_file += 1
            elif f_cat == "💸 자금/결제(Money)": count_money += 1
            elif f_cat == "🛠️ 관리자/내부(Admin)": count_admin += 1

        current_subdomains = {urlparse(u).hostname for u in url_map} - {None}
        new_subdomains = current_subdomains - previous_subdomains if compared else set()
        global_current_subdomains.update(current_subdomains)

        if compared:
            global_new_subdomains.update(new_subdomains)

        total_sub_count = len(current_subdomains)
        new_sub_count = len(new_subdomains)
        sub_dash_mark = f"{total_sub_count} / {new_sub_count if compared else baseline_label}"

        g_passive_tot += new_passive_tot; g_passive_new += domain_new_count
        g_katana_tot += new_katana_tot
        g_jsluice_tot += new_jsluice_tot; g_jsluice_new += jsluice_new
        g_truf += trufflehog_count
        g_server_tot += domain_server_count
        g_tech_tot += domain_tech_count
        g_dorks += domain_dork_count
        g_high_value += domain_high_value_count
        g_2xx += count_2xx; g_40x += count_40x; g_50x += count_50x
        
        g_auth += count_auth; g_obj += count_obj; g_file += count_file; g_money += count_money; g_admin += count_admin

        ws_dash.append([
            dash_idx - 1, escape_formula(raw_target), sub_dash_mark, 
            f"{new_passive_tot} / {domain_new_count if compared else baseline_label}", domain_katana_count,
            f"{new_jsluice_tot} / {jsluice_new if compared else baseline_label}", trufflehog_count,
            domain_server_count, domain_tech_count,
            domain_dork_count, domain_high_value_count, 
            count_auth, count_obj, count_file, count_money, count_admin, # 추가된 카운트 반영
            count_2xx, count_40x, count_50x
        ])

        for c in range(1, len(dash_headers) + 1):
            cell = ws_dash.cell(dash_idx, c)
            cell.font = font_data; cell.border = thin_border
            if c == 2:
                if today_passive_count > 0:
                    cell.hyperlink = f"#'{sheet_title}'!A1"
                    cell.font = Font(name='Malgun Gothic', color='0056B3', underline='single')
                else: cell.font = Font(name='Malgun Gothic', color='777777', italic=True)
            elif c == 3 and new_sub_count > 0: cell.font = Font(name='Malgun Gothic', bold=True, color='E83E8C')

            if today_passive_count > 0 or domain_dork_count > 0:
                if c == 4 and domain_new_count > 0: cell.font = Font(name='Malgun Gothic', bold=True, color='E83E8C')
                elif c == 5 and domain_katana_count > 0: cell.font = Font(name='Malgun Gothic', bold=True, color='E83E8C')
                elif c == 6 and jsluice_new > 0: cell.font = Font(name='Malgun Gothic', bold=True, color='E83E8C')
                elif c == 7 and trufflehog_count > 0: cell.font = Font(name='Malgun Gothic', bold=True, color='E83E8C')
                elif c == 8 and domain_server_count > 0: cell.font = Font(name='Malgun Gothic', bold=True, color='28A745')
                elif c == 9 and domain_tech_count > 0: cell.font = Font(name='Malgun Gothic', bold=True, color='17A2B8')
                elif c == 10 and domain_dork_count > 0: cell.font = Font(name='Malgun Gothic', bold=True, color='E83E8C')
                elif c == 11 and domain_high_value_count > 0: cell.font = Font(name='Malgun Gothic', bold=True, color='E83E8C')
                # 추가된 기능 카운트 색상 하이라이팅
                elif c == 12 and count_auth > 0: cell.font = Font(name='Malgun Gothic', bold=True, color='E83E8C')
                elif c == 13 and count_obj > 0: cell.font = Font(name='Malgun Gothic', bold=True, color='E83E8C')
                elif c == 14 and count_file > 0: cell.font = Font(name='Malgun Gothic', bold=True, color='E83E8C')
                elif c == 15 and count_money > 0: cell.font = Font(name='Malgun Gothic', bold=True, color='E83E8C')
                elif c == 16 and count_admin > 0: cell.font = Font(name='Malgun Gothic', bold=True, color='E83E8C')
            else:
                if c != 2: cell.font = Font(name='Malgun Gothic', color='999999', italic=True)
        dash_idx += 1

        if today_passive_count > 0:
            domain_sheets_data.append((sheet_title, url_map, new_subdomains, postman_folder))

    for raw_target, url_map in matrix_data.items():
        for url, data in url_map.items():
            is_blacklist = any(b in url.lower() for b in blacklist_words)
            current_status = probe_state(url, status_codes, blacklist_words, junk_extensions)
            is_new_subdomain = urlparse(url).hostname in global_new_subdomains
            sub_mark = ("🌟 신규" if is_new_subdomain else "-") if compared else baseline_label
            c_server, c_tech = server_info.get(url, '-'), tech_info.get(url, '-')
            tools_str, files_str = ", ".join(sorted(list(data["tools"]))), ", ".join(sorted(list(data["files"]))) if data["files"] else "-"
            is_new_mark = data["marker"]

            reason = ""
            parts = urlparse(url)
            path = parts.path.lower()
            combined_context = f"{url} {c_server} {c_tech}".lower()
            if is_blacklist:
                reason = "[Warning]"
            elif any(keyword in combined_context for keyword in high_value_kw):
                reason = "[High-Value]"
            elif regex_infra_paths.search(path):
                reason = "[Infra]"
            elif regex_sensitive_exts.search(path):
                reason = "[File]"
            elif regex_sensitive_paths.search(path):
                reason = "[Path]"
            elif regex_credential_params.search(parts.query):
                reason = "[Param]"

            if reason:
                reason = evidence_label(reason, url, c_server, c_tech)
                high_risk_records.append({
                    "is_new_mark": is_new_mark, "sub_mark": sub_mark, "tools_str": tools_str,
                    "files_str": files_str, "current_status": current_status, "server": c_server,
                    "tech": c_tech, "raw_target": raw_target, "url": url, "reason": reason,
                    "is_new": data.get("is_new", False), "is_new_sub": is_new_subdomain,
                    "priority": get_status_priority(current_status)
                })

    subdomain_analysis_results = {}
    if global_current_subdomains and not offline:
        print(f"[*] Wayback 연혁 분석 가동 (대상 서버 상태 확인 생략, 총 {len(global_current_subdomains)}개)...", flush=True)
        subdomain_analysis_results = asyncio.run(analyze_all_subdomains(list(global_current_subdomains)))

    # =========================================================================
    # 3. 규칙 일치 근거별 검토 후보 시트 생성
    # =========================================================================
    def host_evidence(record):
        return urlparse(record["url"]).hostname or "", record["reason"]

    high_risk_records.sort(key=lambda x: (not x["is_new"], x["priority"], x["raw_target"], x["url"]))
    if include_excel:
        high_risk_records.sort(key=host_evidence)
    ws_high = wb.create_sheet(title=RISK_SHEET)
    high_headers = ["No", "규칙 일치 근거", "📡 응답 상태", "대상 URL", "🏢 타겟 도메인", "🔥 신규여부", "🌟 신규 서브", "🌐 웹 서버", "🛠️ 기술 스택", "📂 소스 출처", "📜 발견된 JS 파일명"]
    if include_excel:
        high_headers.append("같은 호스트·근거의 URL 수")
    ws_high.append(high_headers)
    for c in range(1, len(high_headers) + 1):
        ws_high.cell(1, c).font = font_header; ws_high.cell(1, c).fill = fill_header
        ws_high.cell(1, c).alignment = align_center; ws_high.cell(1, c).border = thin_border

    high_risk_idx = 2
    for hr in high_risk_records:
        ws_high.append([high_risk_idx - 1, escape_formula(hr["reason"]), hr["current_status"], escape_formula(hr["url"]), escape_formula(hr["raw_target"]), hr["is_new_mark"], hr["sub_mark"], escape_formula(hr["server"]), escape_formula(hr["tech"]), escape_formula(hr["tools_str"]), escape_formula(hr["files_str"])])
        for c in range(1, 12):
            cell = ws_high.cell(high_risk_idx, c)
            cell.font = font_data; cell.border = thin_border
            if (high_risk_idx % 2) == 0: cell.fill = fill_zebra

            if c == 3:
                cell.fill = PatternFill(start_color=get_status_color(hr["current_status"]), end_color=get_status_color(hr["current_status"]), fill_type='solid')
                cell.font = Font(name='Malgun Gothic', bold=True, color='FFFFFF'); cell.alignment = align_center
            elif c == 6 and hr["is_new"]: cell.font = Font(name='Malgun Gothic', bold=True, color='E83E8C'); cell.alignment = align_center
            elif c == 7 and hr["is_new_sub"]: cell.font = Font(name='Malgun Gothic', bold=True, color='E83E8C'); cell.alignment = align_center
            elif c in [2, 4, 5, 8, 9, 10, 11]: cell.alignment = align_left
            else: cell.alignment = align_center
        high_risk_idx += 1

    if include_excel:
        ws_high.sheet_properties.outlinePr.summaryBelow = False
        first_row = 2
        for _, group in groupby(high_risk_records, key=host_evidence):
            count = sum(1 for _ in group)
            ws_high.cell(first_row, len(high_headers), count)
            if count > 1:
                ws_high.row_dimensions.group(first_row + 1, first_row + count - 1, hidden=True)
                ws_high.row_dimensions[first_row].collapsed = True
            first_row += count

    # =========================================================================
    # 4. 🌐 서브도메인 연혁(Wayback) 시트 생성
    # =========================================================================
    if global_current_subdomains:
        ws_subs = wb.create_sheet(title="🌐 서브도메인 연혁(Wayback)")
        _, host_observations = coverage({"urls": [
            (url, "", str(probe_state(url, status_codes, blacklist_words, junk_extensions)))
            for url in all_today_raw_urls
        ]})
        subs_headers = ["No", "📡 호스트 루트 상태", "🌐 서브도메인 (Subdomain)", "📅 최초 발견일 (Wayback)",
                        "🔥 신규 여부", "하위 URL 응답 수", "하위 URL 수", "루트 주소별 상태"]
        ws_subs.append(subs_headers)
        for c in range(1, len(subs_headers) + 1):
            ws_subs.cell(1, c).font = font_header; ws_subs.cell(1, c).fill = fill_header
            ws_subs.cell(1, c).alignment = align_center; ws_subs.cell(1, c).border = thin_border

        sub_idx = 2
        sorted_subs = sorted(list(global_current_subdomains), key=lambda x: (x not in global_new_subdomains, x))
        for sub in sorted_subs:
            is_new_mark = ("🌟 신규" if sub in global_new_subdomains else "-") if compared else baseline_label
            analysis = subdomain_analysis_results.get(sub, {"wayback": "기록 없음", "status": "NotProbed"})
            first_seen, status = analysis["wayback"], analysis["status"]
            observation = host_observations[sub]
            roots = observation["roots"]
            root_details = "\n".join(f"{origin} {', '.join(states)}" for origin, states in sorted(roots.items()))
            if roots:
                states = {state for group in roots.values() for state in group}
                status = next(iter(states)) if len(states) == 1 else "루트 주소별 상태 참조"
            ws_subs.append([sub_idx - 1, status, escape_formula(sub), first_seen, is_new_mark,
                            observation["childResponses"], observation["childTotal"], root_details])
            for c in range(1, len(subs_headers) + 1):
                cell = ws_subs.cell(sub_idx, c)
                cell.font = font_data; cell.border = thin_border
                if (sub_idx % 2) == 1: cell.fill = fill_zebra

                if c == 2:
                    cell.fill = PatternFill(start_color=get_status_color(status), end_color=get_status_color(status), fill_type='solid')
                    cell.font = Font(name='Malgun Gothic', bold=True, color='FFFFFF'); cell.alignment = align_center
                elif c == 3: cell.alignment = align_left
                elif c == 8: cell.alignment = Alignment(horizontal="left", vertical="center", wrap_text=True)
                elif c == 4 and first_seen != "기록 없음": cell.font = Font(name='Malgun Gothic', bold=True, color='28A745'); cell.alignment = align_center
                elif c == 5 and sub in global_new_subdomains: cell.font = Font(name='Malgun Gothic', bold=True, color='E83E8C'); cell.alignment = align_center
                else: cell.alignment = align_center
            sub_idx += 1

    # =========================================================================
    # 5. 🔍 OSINT Dorking 시트 생성
    # =========================================================================
    if dork_results:
        ws_dork = wb.create_sheet(title="🔍 OSINT Dorking")
        dork_headers = ["No", "🚨 위험도", "🎯 발견된 인덱싱 URL", "🏢 타겟 도메인", "⌨️ 사용된 Dork 쿼리"]
        ws_dork.append(dork_headers)
        dork_fill = PatternFill(start_color='4285F4', end_color='4285F4', fill_type='solid')
        for c in range(1, 6):
            ws_dork.cell(1, c).font = font_header; ws_dork.cell(1, c).fill = dork_fill
            ws_dork.cell(1, c).alignment = align_center; ws_dork.cell(1, c).border = thin_border

        for idx, res in enumerate(dork_results, 1):
            ws_dork.append([idx, escape_formula(res['risk']), escape_formula(res['url']), escape_formula(res['target']), escape_formula(res['dork'])])
            for c in range(1, 6):
                cell = ws_dork.cell(idx + 1, c)
                cell.font = font_data; cell.border = thin_border
                if (idx % 2) == 1: cell.fill = fill_zebra

                if c == 2:
                    cell.alignment = align_center
                    if "High" in res['risk']: cell.font = Font(name='Malgun Gothic', bold=True, color='DC3545')
                    elif "Medium" in res['risk']: cell.font = Font(name='Malgun Gothic', bold=True, color='FD7E14')
                elif c in [3, 4, 5]: cell.alignment = align_left
                else: cell.alignment = align_center

    # =========================================================================
    # 6. 나머지 도메인별 상세 시트들 생성 (기능 5개 그룹으로 최상단 정렬 분리)
    # =========================================================================
    for sheet_title, url_map, new_subdomains, postman_folder in domain_sheets_data:
        ws = wb.create_sheet(title=sheet_title)
        ws.append(["🔙 대시보드로 돌아가기 (Return to Dashboard)"])
        # === [수정] 10개 열에 맞춰 병합 ===
        ws.merge_cells('A1:J1')
        back_cell = ws.cell(row=1, column=1)
        back_cell.hyperlink = "#'Summary Dashboard'!A1"; back_cell.font = Font(name='Malgun Gothic', size=11, bold=True, color='0056B3', underline='single')
        back_cell.fill = PatternFill(start_color='E9ECEF', end_color='E9ECEF', fill_type='solid'); back_cell.alignment = align_left

        # === [수정] 기능(Function) 열 추가 반영 ===
        domain_headers = ["No", "⚙️ 기능(Function)", "📡 응답 상태", "🎯 타겟 절대 경로 (URL)", "🔥 신규여부", "🌟 신규 서브", "🌐 웹 서버", "🛠️ 기술 스택", "📂 소스 출처", "📜 발견된 JS 파일명"]
        ws.append(domain_headers)
        for c in range(1, 11): 
            ws.cell(2, c).font = font_header; ws.cell(2, c).fill = fill_header
            ws.cell(2, c).alignment = align_center; ws.cell(2, c).border = thin_border

        # === [수정] 5개의 기능 분류(우선순위 1~5)를 기준으로 최상단에 자동 정렬되도록 소팅 옵션 추가 ===
        sorted_urls = sorted(url_map.items(), key=lambda x: (
            get_function_priority(get_function_category(x[0])), # 1순위: 기능
            not x[1].get("is_new", False),                      # 2순위: 신규 여부
            get_status_priority(probe_state(x[0], status_codes, blacklist_words, junk_extensions)), # 3순위: 응답 상태
            x[0]
        ))

        for sub_idx, (url, data) in enumerate(sorted_urls, 1):
            if sub_idx > 1048500: break
            tools_str, files_str = ", ".join(sorted(list(data["tools"]))), ", ".join(sorted(list(data["files"]))) if data["files"] else "-"
            is_new_mark = data["marker"]
            is_blacklist = any(b in url.lower() for b in blacklist_words)

            if not is_blacklist:
                shared_url = postman_privacy.redact_text(url)
                parsed_pm = urlparse(shared_url)
                postman_folder["item"].append({"name": parsed_pm.path if parsed_pm.path else "/", "request": {"method": "GET", "description": "Method inferred from a URL only. Confirm the actual request before sending.", "header": [], "url": {"raw": shared_url, "protocol": parsed_pm.scheme, "host": parsed_pm.netloc.split('.'), "path": [p for p in parsed_pm.path.split('/') if p], "query": [{"key": k, "value": v} for k, v in parse_qsl(parsed_pm.query, keep_blank_values=True)]}}})

            current_status = probe_state(url, status_codes, blacklist_words, junk_extensions)
            is_new_subdomain = urlparse(url).hostname in new_subdomains
            sub_mark = ("🌟 신규" if is_new_subdomain else "-") if compared else baseline_label
            c_server, c_tech = server_info.get(url, '-'), tech_info.get(url, '-')
            
            # --- 개별 URL 기능 추출 ---
            f_cat = get_function_category(url)

            # === [수정] 10개 열 데이터 매핑 ===
            ws.append([sub_idx, f_cat, current_status, escape_formula(url), is_new_mark, sub_mark, escape_formula(c_server), escape_formula(c_tech), escape_formula(tools_str), escape_formula(files_str)])
            
            for c in range(1, 11):
                cell = ws.cell(sub_idx + 2, c)
                cell.font = font_data; cell.border = thin_border
                if ((sub_idx+2) % 2) == 1: cell.fill = fill_zebra

                if c == 3: # 응답 상태
                    cell.fill = PatternFill(start_color=get_status_color(current_status), end_color=get_status_color(current_status), fill_type='solid')
                    cell.font = Font(name='Malgun Gothic', bold=True, color='FFFFFF'); cell.alignment = align_center
                elif c == 2: # 기능 분류
                    if f_cat != "기타(Others)": cell.font = Font(name='Malgun Gothic', bold=True, color='0056B3')
                    cell.alignment = align_center
                elif c == 5 and data.get("is_new", False): cell.font = Font(name='Malgun Gothic', bold=True, color='E83E8C'); cell.alignment = align_center
                elif c == 6 and is_new_subdomain: cell.font = Font(name='Malgun Gothic', bold=True, color='E83E8C'); cell.alignment = align_center
                elif c in [4, 7, 8, 9, 10]: cell.alignment = align_left # 한 칸씩 밀린 텍스트 좌측 정렬 처리
                else: cell.alignment = align_center

        if postman_folder["item"]: postman_collection["item"].append(postman_folder)

    if dash_idx > 2:
        g_sub_tot, g_sub_new = len(global_current_subdomains), len(global_new_subdomains)
        # === [수정] 대시보드 하단 총 합계도 컬럼 증가분 매핑 ===
        ws_dash.append([
            "", "📊 총 합계 (Total)", f"{g_sub_tot} / {g_sub_new if compared else baseline_label}", f"{g_passive_tot} / {g_passive_new if compared else baseline_label}",
            g_katana_tot, f"{g_jsluice_tot} / {g_jsluice_new if compared else baseline_label}", g_truf,
            g_server_tot, g_tech_tot, g_dorks, g_high_value, 
            g_auth, g_obj, g_file, g_money, g_admin,
            g_2xx, g_40x, g_50x
        ])
        for c in range(1, len(dash_headers) + 1):
            cell = ws_dash.cell(dash_idx, c)
            cell.font = Font(name='Malgun Gothic', size=11, bold=True, color='FFFFFF'); cell.fill = PatternFill(start_color='1F4E78', end_color='1F4E78', fill_type='solid')
            cell.border = thin_border; cell.alignment = align_center if c != 2 else align_left

    sheet_order = ["Summary Dashboard", "🔄 Status Changes", "🔐 Secrets (검토)", "📝 Review Queue", RISK_SHEET, "🌐 서브도메인 연혁(Wayback)", "🔍 OSINT Dorking"]
    ordered_sheets = []
    for title in sheet_order:
        if title in wb.sheetnames:
            ordered_sheets.append(wb[title])

    for sheet in wb.worksheets:
        if sheet not in ordered_sheets:
            ordered_sheets.append(sheet)

    wb._sheets = ordered_sheets

    if all_today_discovered_urls:
        cursor.executemany("INSERT OR IGNORE INTO master_urls (url) VALUES (?)", [(u,) for u in list(set(all_today_discovered_urls))])
        today_subs = global_current_subdomains
        if today_subs: cursor.executemany("INSERT OR IGNORE INTO historical_subdomains (subdomain) VALUES (?)", [(s,) for s in today_subs])
        conn.commit()
    cursor.executemany("INSERT INTO probe_history(url,status,last_seen) VALUES(?,?,?) ON CONFLICT(url) DO UPDATE SET status=excluded.status,last_seen=excluded.last_seen",
                       [(url, str(status), datetime.now().isoformat()) for url, status in status_codes.items()])
    conn.commit()
    conn.close()

    if global_new_subdomains:
        with open(output_dir / "new_subdomains.txt", 'w', encoding='utf-8') as f:
            for sub in sorted(global_new_subdomains): f.write(sub + '\n')
    else:
        (output_dir / "new_subdomains.txt").unlink(missing_ok=True)

    # =========================================================================
    # 열 너비(Width) 자동 맞춤 조정 (변경된 헤더명 기준 매핑)
    # =========================================================================
    for sheet in wb.worksheets:
        header_row_val = 1 if sheet.title in ["Summary Dashboard", "🔄 Status Changes", "🔐 Secrets (검토)", "📝 Review Queue", RISK_SHEET, "🌐 서브도메인 연혁(Wayback)", "🔍 OSINT Dorking"] else 2
        for col_idx, col in enumerate(sheet.columns, 1):
            col_letter = get_column_letter(col_idx)
            header = str(sheet.cell(header_row_val, col_idx).value or "")

            if header in ["🎯 타겟 절대 경로 (URL)", "대상 URL", "🎯 타겟 URL", "🎯 발견된 인덱싱 URL", "⌨️ 사용된 Dork 쿼리"]: sheet.column_dimensions[col_letter].width = 80
            elif header == "📜 발견된 JS 파일명": sheet.column_dimensions[col_letter].width = 50  
            elif header in ["규칙 일치 근거", "🌐 서브도메인 (Subdomain)", "루트 주소별 상태"]: sheet.column_dimensions[col_letter].width = 55
            elif header in ["📊 누적 / 🔥 신규 URL", "jsluice (누적 / 신규)", "🌟 서브도메인 (누적/신규)", "📅 최초 발견일 (Wayback)", "🏢 타겟 도메인", "⚙️ 기능(Function)"]: sheet.column_dimensions[col_letter].width = 28
            elif header in ["🛠️ 기술 스택", "🌐 웹 서버", "기술 스택 탐지", "웹 서버 탐지", "📂 소스 출처"]: sheet.column_dimensions[col_letter].width = 25
            elif header in ["📡 응답 상태", "🔥 신규여부", "🌟 신규 서브", "🔮 잠재적 위험 확률 (%)", "🔍 OSINT Dorks", "키워드 일치 URL", "Katana 탐지", "🚨 위험도"]: sheet.column_dimensions[col_letter].width = 18
            # === [수정] 5개의 기능 분류 컬럼 너비 설정 ===
            elif header in ["🔑 인증(Auth)", "📦 객체(Object)", "📁 파일(File)", "💸 자금(Money)", "🛠️ 관리자(Admin)"]: sheet.column_dimensions[col_letter].width = 15
            else: sheet.column_dimensions[col_letter].width = 18

    ws_dash.column_dimensions['B'].width = 35
    output = output_dir / f"passive_recon_report_{now_str}.html"
    discovery = read_crawl_features(workspace / "results", targets) if feature_discovery else None
    request_load = build_request_load(workspace / "results", targets, mode=load_mode,
                                      screenshots=load_screenshots, bookshop=feature_walk_path is not None,
                                      expected_workers=load_workers)
    execution_options = {
        "mode": load_mode,
        "screenshots": load_screenshots,
        "featurePacketClassification": feature_discovery,
        "externalVerification": external_verification,
    }
    generate_dashboard(wb, output, targets, js_url_converter.values(), previous_dir, baseline=baseline,
                       response_counts=response_counts, feature_walk=feature_walk, feature_discovery=discovery,
                       request_load=request_load, execution_options=execution_options)
    if include_excel:
        wb.save(output.with_suffix(".xlsx"))
    wb.close()
    with open(output_dir / f'postman_collection_{now_str}.json', 'w', encoding='utf-8') as f: json.dump(postman_collection, f, indent=4, ensure_ascii=False)

    print(f"[+] HTML 대시보드 생성 완료 · {output}", flush=True)
    return output

if __name__ == '__main__':
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument("--excel", action="store_true", help="Excel 호환본도 함께 저장")
    parser.add_argument("--feature-walk", type=Path, help="이번 실행에서 수집한 기능별 브라우저 기록 JSON")
    parser.add_argument("--feature-discovery", action=argparse.BooleanOptionalAction, help="이번 실행의 Katana HTML 기능 관찰을 표시")
    parser.add_argument("--load-mode", choices=("full", "collect", "bounded-probe"), help="실행 모드별 요청 시간 기록 대조")
    parser.add_argument("--load-workers", type=int, help="예상한 병렬 작업 수와 수신한 시간 기록 대조")
    parser.add_argument("--load-screenshots", action=argparse.BooleanOptionalAction, help="스크린샷 단계 선택 여부를 기록")
    parser.add_argument("--report-external-verification", action=argparse.BooleanOptionalAction,
                        help="보고서에 외부 검증 옵션 선택 여부를 기록")
    args = parser.parse_args()
    build_advanced_excel_report(include_excel=args.excel, feature_walk_path=args.feature_walk,
                                feature_discovery=args.feature_discovery, load_mode=args.load_mode,
                                load_screenshots=args.load_screenshots, load_workers=args.load_workers,
                                external_verification=args.report_external_verification)
