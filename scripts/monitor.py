#!/usr/bin/env python3
"""해외 전통·보완대체의학 교육 평가인증기관 변경 모니터링.

각 기관의 공식 페이지를 내려받아 본문 텍스트를 정규화하고 해시로 비교한다.
변경이 감지되면 data/changes.jsonl 에 이력을 남기고, docs/data/status.json 을
갱신해 GitHub Pages 대시보드가 읽도록 한다.

GEMINI_API_KEY 가 있으면 변경 내용의 한국어 3줄 요약을 생성하고,
없으면 해시 비교·메타데이터 수집·변경 감지는 그대로 동작한다(폴백).
"""

from __future__ import annotations

import argparse
import difflib
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path

import requests
from bs4 import BeautifulSoup

sys.path.insert(0, str(Path(__file__).resolve().parent))
import newsfeed  # noqa: E402

try:  # 뉴스(RSS) 피드를 점검할 때 나오는 파서 경고가 로그를 가리지 않게 한다.
    from bs4 import XMLParsedAsHTMLWarning
    import warnings

    warnings.filterwarnings("ignore", category=XMLParsedAsHTMLWarning)
except Exception:  # noqa: BLE001
    pass

try:  # TLS 지문까지 브라우저와 맞춰 주는 선택 의존성(있으면 사용)
    from curl_cffi import requests as cffi_requests
    HAVE_CFFI = True
except Exception:  # noqa: BLE001
    cffi_requests = None
    HAVE_CFFI = False

ROOT = Path(__file__).resolve().parents[1]
CATALOG_PATH = ROOT / "catalog" / "agencies.json"
SNAP_DIR = ROOT / "data" / "snapshots"
CHANGES_PATH = ROOT / "data" / "changes.jsonl"
OUT_DIR = ROOT / "docs" / "data"
STATUS_PATH = OUT_DIR / "status.json"
CHANGES_JSON_PATH = OUT_DIR / "changes.json"
CURATED_PATH = ROOT / "data" / "curated_summaries.json"
MANUAL_DIR = ROOT / "data" / "manual"
# 한 번이라도 목록에 올라온 항목의 열쇠(URL·제목). 목록 창이 밀리거나 순서가 바뀌며
# 몇 달 지난 공지가 다시 위로 올라와도 '새 소식'으로 기록하지 않기 위한 기록이다.
SEEN_PATH = ROOT / "data" / "seen_items.json"
SEEN_LIMIT_PER_AGENCY = 300

KST = timezone(timedelta(hours=9))
UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36"
)
HEADERS = {
    "User-Agent": UA,
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9,ko;q=0.8,ja;q=0.7",
}
TIMEOUT = 25
CONNECT_TIMEOUT = 8
MAX_TEXT = 40000
MAX_HEADINGS = 120
MAX_DIFF_LINES = 14
MAX_DIFF_CHARS = 1200

NOISE = re.compile(
    r"(?i)^(©|copyright\b|all rights reserved|무단 ?전재|이용약관|개인정보 ?처리방침$"
    r"|accept all|we use cookies|this site uses cookies|skip to (main )?content$)"
)
CHANGE_HISTORY_LIMIT = 60
# 새 소식으로 기록할 게시일 범위. 목록 창(상위 6건)이 밀리거나 다시 정렬될 때
# 몇 달 전 공지가 '새 소식'으로 올라오던 문제를 막는다.
FRESH_MAX_AGE_DAYS = 60
CHALLENGE = re.compile(
    r"(?i)(just a moment|browser verification|__browser-challenge|security verification"
    r"|checking your browser|attention required|access denied"
    r"|enable javascript and cookies|cf-chl|ddos protection|are you a robot"
    r"|request unsuccessful|incapsula incident)"
)


# --------------------------------------------------------------------------- #
# 수집
# --------------------------------------------------------------------------- #
def _requests_get(url: str) -> dict:
    tls_verified = True
    try:
        r = requests.get(url, headers=HEADERS, timeout=(CONNECT_TIMEOUT, TIMEOUT), allow_redirects=True)
    except requests.exceptions.SSLError:
        # 일부 정부·기관 사이트는 중간 인증서가 빠져 브라우저 외 클라이언트에서
        # 체인이 끊긴다. 점검 목적의 본문 수집에 한해 검증을 건너뛰고 표시를 남긴다.
        tls_verified = False
        try:
            r = requests.get(url, headers=HEADERS, timeout=(CONNECT_TIMEOUT, TIMEOUT),
                             allow_redirects=True, verify=False)
        except Exception as exc:  # noqa: BLE001
            return {
                "status": None, "final_url": url, "body": b"", "method": "requests",
                "error": f"{type(exc).__name__}: {exc}", "tls_verified": tls_verified,
            }
    except Exception as exc:  # noqa: BLE001 - 네트워크 오류는 그대로 기록
        return {
            "status": None, "final_url": url, "body": b"", "method": "requests",
            "error": f"{type(exc).__name__}: {exc}", "tls_verified": tls_verified,
        }
    return {
        "status": r.status_code,
        "final_url": str(r.url),
        "body": r.content,
        "method": "requests",
        "error": None,
        "tls_verified": tls_verified,
    }


def _cffi_get(url: str) -> dict:
    """브라우저 TLS 지문(curl_cffi impersonate)으로 재시도.

    일부 기관은 파이썬 requests 의 TLS 지문을 보고 연결을 끊거나 403 을 준다.
    Chrome 지문으로 바꾸면 정상 응답하는 경우가 있어 두 번째 경로로 쓴다.
    """
    if not HAVE_CFFI:
        return {"status": None, "final_url": url, "body": b"", "method": "cffi",
                "error": "curl_cffi not installed", "tls_verified": True}
    last: dict = {"status": None, "final_url": url, "body": b"", "method": "cffi",
                  "error": "curl_cffi failed", "tls_verified": True}
    for profile in ("chrome", "chrome124"):
        try:
            r = cffi_requests.get(
                url, impersonate=profile, timeout=TIMEOUT, allow_redirects=True, verify=False,
                headers={"Accept-Language": "en-US,en;q=0.9,ko;q=0.8"},
            )
            last = {
                "status": r.status_code,
                "final_url": str(r.url),
                "body": r.content,
                "method": "cffi",
                "error": None if r.status_code < 400 else f"HTTP {r.status_code}",
                "tls_verified": True,
            }
            if r.status_code < 400 and len(r.content) > 200:
                return last
        except Exception as exc:  # noqa: BLE001
            last = {"status": None, "final_url": url, "body": b"", "method": "cffi",
                    "error": f"{type(exc).__name__}: {exc}", "tls_verified": True}
    return last


def _curl_get(url: str) -> dict:
    """curl 폴백.

    일부 기관(WAF)은 TLS 지문으로 파이썬 클라이언트를 끊는다. curl 은 통과하는
    경우가 있어 다음 경로로 사용한다(TLS 1.2·HTTP/1.1 강제까지 시도).
    """
    if not shutil.which("curl"):
        return {"status": None, "final_url": url, "body": b"", "method": "curl",
                "error": "curl not installed", "tls_verified": True}
    last: dict = {"status": None, "final_url": url, "body": b"", "method": "curl",
                  "error": "curl failed", "tls_verified": True}
    for extra in ([], ["--tls-max", "1.2"], ["--http1.1"]):
        fd, path = tempfile.mkstemp(prefix="kikom-")
        os.close(fd)
        try:
            proc = subprocess.run(
                [
                    "curl", "-sSL", "--compressed", "--max-time", str(TIMEOUT),
                    "-A", UA,
                    "-H", "Accept-Language: en-US,en;q=0.9,ko;q=0.8",
                    *extra,
                    "-o", path, "-w", "%{http_code}\t%{url_effective}", url,
                ],
                capture_output=True, text=True, timeout=TIMEOUT + 20, check=False,
            )
            meta = (proc.stdout or "").strip().split("\t")
            code = int(meta[0]) if meta and meta[0].isdigit() else None
            final = meta[1] if len(meta) > 1 and meta[1] else url
            body = Path(path).read_bytes()
            last = {
                "status": code,
                "final_url": final,
                "body": body,
                "method": "curl",
                "error": None if code else (proc.stderr or "curl failed")[:200],
                "tls_verified": True,
            }
            if code and code < 400 and body:
                return last
        except Exception as exc:  # noqa: BLE001
            last = {"status": None, "final_url": url, "body": b"", "method": "curl",
                    "error": f"{type(exc).__name__}: {exc}", "tls_verified": True}
        finally:
            Path(path).unlink(missing_ok=True)
    return last


# --------------------------------------------------------------------------- #
# 브라우저 확인(작업증명) 페이지
# --------------------------------------------------------------------------- #
# 일부 기관(ETCMA 등)은 일반 클라이언트에 “브라우저 확인” 페이지를 주고, 그 안의
# 스크립트가 SHA-256 작업증명을 풀어 /__bot-check 에 제출한 뒤에 본문을 내준다.
# 사람이 브라우저를 여는 것과 같은 절차를 한 번 수행해 본문을 받는다.
_SHA_K = (
    0x428A2F98, 0x71374491, 0xB5C0FBCF, 0xE9B5DBA5, 0x3956C25B, 0x59F111F1, 0x923F82A4, 0xAB1C5ED5,
    0xD807AA98, 0x12835B01, 0x243185BE, 0x550C7DC3, 0x72BE5D74, 0x80DEB1FE, 0x9BDC06A7, 0xC19BF174,
    0xE49B69C1, 0xEFBE4786, 0x0FC19DC6, 0x240CA1CC, 0x2DE92C6F, 0x4A7484AA, 0x5CB0A9DC, 0x76F988DA,
    0x983E5152, 0xA831C66D, 0xB00327C8, 0xBF597FC7, 0xC6E00BF3, 0xD5A79147, 0x06CA6351, 0x14292967,
    0x27B70A85, 0x2E1B2138, 0x4D2C6DFC, 0x53380D13, 0x650A7354, 0x766A0ABB, 0x81C2C92E, 0x92722C85,
    0xA2BFE8A1, 0xA81A664B, 0xC24B8B70, 0xC76C51A3, 0xD192E819, 0xD6990624, 0xF40E3585, 0x106AA070,
    0x19A4C116, 0x1E376C08, 0x2748774C, 0x34B0BCB5, 0x391C0CB3, 0x4ED8AA4A, 0x5B9CCA4F, 0x682E6FF3,
    0x748F82EE, 0x78A5636F, 0x84C87814, 0x8CC70208, 0x90BEFFFA, 0xA4506CEB, 0xBEF9A3F7, 0xC67178F2,
)
_U32 = 0xFFFFFFFF


def _sha256_first_word(token: bytes, nonce: int) -> int:
    """확인 페이지 스크립트와 같은 방식(SHA-256 첫 워드에 nonce 를 넣은 값)을 계산한다."""
    words = [0] * 64
    for i in range(min(32, len(token))):
        words[i >> 2] |= token[i] << (24 - 8 * (i & 3))
    words[8] = nonce
    words[9] = 0x80000000
    words[15] = (len(token) + 4) * 8
    for i in range(16, 64):
        x, y = words[i - 15], words[i - 2]
        s0 = ((x >> 7) | (x << 25)) ^ ((x >> 18) | (x << 14)) ^ (x >> 3)
        s1 = ((y >> 17) | (y << 15)) ^ ((y >> 19) | (y << 13)) ^ (y >> 10)
        words[i] = (words[i - 16] + s0 + words[i - 7] + s1) & _U32
    a, b, c, d = 0x6A09E667, 0xBB67AE85, 0x3C6EF372, 0xA54FF53A
    e, f, g, h = 0x510E527F, 0x9B05688C, 0x1F83D9AB, 0x5BE0CD19
    rr = lambda v, n: ((v >> n) | (v << (32 - n))) & _U32  # noqa: E731
    for i in range(64):
        s1 = rr(e, 6) ^ rr(e, 11) ^ rr(e, 25)
        ch = (e & f) ^ (~e & g)
        t1 = (h + s1 + ch + _SHA_K[i] + words[i]) & _U32
        s0 = rr(a, 2) ^ rr(a, 13) ^ rr(a, 22)
        maj = (a & b) ^ (a & c) ^ (b & c)
        t2 = (s0 + maj) & _U32
        h, g, f, e = g, f, e, (d + t1) & _U32
        d, c, b, a = c, b, a, (t1 + t2) & _U32
    return (0x6A09E667 + a) & _U32


def _solve_pow(token: str, difficulty: int, budget: float = 45.0) -> str | None:
    if difficulty > 5:
        return None
    target = 2 ** (32 - 4 * difficulty)
    raw = token.encode()
    deadline = time.time() + budget
    nonce = 0
    while nonce <= 0xFFFFFFFF:
        if _sha256_first_word(raw, nonce) < target:
            return f"{nonce:08x}"
        nonce += 1
        if (nonce & 8191) == 0 and time.time() > deadline:
            return None
    return None


def _pow_challenge(result: dict) -> bool:
    body = result.get("body") or b""
    if not body or len(body) > 40000:
        return False
    head = body[:20000].decode("utf-8", "ignore")
    return "__bot-check" in head and "powDifficulty" in head


def _pow_get(url: str) -> dict | None:
    """브라우저 확인(작업증명) 페이지를 풀었다가 다시 받아 온 결과를 돌려준다."""
    try:
        session = (cffi_requests.Session(impersonate="chrome") if HAVE_CFFI
                   else requests.Session())
        first = session.get(url, timeout=(CONNECT_TIMEOUT, TIMEOUT), allow_redirects=True, verify=False)
        html = first.text[:20000]
        token = re.search(r'const token = "([0-9a-fA-F]+)"', html)
        diff = re.search(r"powDifficulty = (\d+)", html)
        if not (token and diff):
            return None
        proof = _solve_pow(token.group(1), int(diff.group(1)))
        if not proof:
            return None
        scheme, host = re.match(r"(https?)://([^/]+)", url).groups()
        session.post(
            f"{scheme}://{host}/__bot-check",
            params={"score": 0, "token": token.group(1), "proof": proof},
            timeout=(CONNECT_TIMEOUT, TIMEOUT), allow_redirects=False, verify=False,
        )
        second = session.get(url, timeout=(CONNECT_TIMEOUT, TIMEOUT), allow_redirects=True, verify=False)
        return {
            "status": second.status_code,
            "final_url": str(second.url),
            "body": second.content,
            "method": "browser-check",
            "error": None if second.status_code < 400 else f"HTTP {second.status_code}",
            "tls_verified": True,
        }
    except Exception as exc:  # noqa: BLE001
        print(f"  브라우저 확인 처리 실패({url}): {type(exc).__name__}", file=sys.stderr)
        return None


def fetch_with_retry(url: str) -> dict:
    """한 번의 403·빈 응답으로 ‘확인 불가’가 되지 않게 짧게 쉬었다 한 번 더 시도한다."""
    result = fetch(url)
    if _usable(result):
        return result
    # 202(확인 대기)는 서버가 잠시 뒤 본문을 주는 경우가 있어 조금 더 기다린다.
    time.sleep(3 if result.get("status") in (202, 203) else 2.5)
    second = fetch(url)
    if _usable(second):
        return second
    # 둘 다 실패하면 상태 코드·설명이 더 많은 쪽을 남긴다.
    return second if (second.get("status") or second.get("error")) else result


def _challenged(result: dict) -> bool:
    """브라우저 확인·보안 검증 안내 페이지를 정상 응답에서 걸러 낸다."""
    body = result.get("body") or b""
    if not body:
        return False
    head = body[:6000].decode("utf-8", "ignore")
    return bool(CHALLENGE.search(head))


def _usable(result: dict) -> bool:
    status = result.get("status")
    return bool(status and status < 400 and len(result.get("body") or b"") > 200
                and not _challenged(result))


def _dns_failure(result: dict) -> bool:
    text = (result.get("error") or "").lower()
    return any(key in text for key in (
        "could not resolve", "name or service not known", "name resolution",
        "dns", "nodename nor servname",
    ))


def _timeout_failure(result: dict) -> bool:
    text = (result.get("error") or "").lower()
    return "time" in text and ("out" in text or "exceed" in text)


def fetch(url: str) -> dict:
    """requests → 브라우저 TLS 지문(curl_cffi) → curl 순으로 시도한다.

    정상 본문을 얻은 첫 경로를 쓰고, 모두 실패하면 가장 정보가 많은 결과를 남긴다.
    도메인이 사라진 경우(DNS 실패)와 연속 시간 초과는 다른 경로로도 결과가
    달라지지 않으므로 곧바로 마친다. 브라우저 확인(작업증명) 페이지가 오면
    그 문제를 풀어 본문을 받는 경로를 한 번 더 시도한다.
    """
    attempts: list[dict] = []
    for getter in (_requests_get, _cffi_get, _curl_get):
        result = getter(url)
        attempts.append(result)
        if _usable(result):
            result["error"] = None
            return result
        if _pow_challenge(result):
            solved = _pow_get(url)
            if solved is not None:
                attempts.append(solved)
                if _usable(solved):
                    solved["error"] = None
                    return solved
        if _dns_failure(result):
            break
        if _timeout_failure(result) and len(attempts) >= 2:
            break
    # 모두 실패: 상태 코드가 있는 결과를 우선, 없으면 오류 메시지가 있는 결과
    with_status = [a for a in attempts if a.get("status")]
    if with_status:
        return with_status[0]
    for attempt in attempts:
        if attempt.get("error"):
            return attempt
    return attempts[-1] if attempts else {
        "status": None, "final_url": url, "body": b"", "method": "none",
        "error": "no attempt", "tls_verified": True,
    }


# --------------------------------------------------------------------------- #
# 브라우저 렌더링(자바스크립트로 화면을 그리는 기관용)
# --------------------------------------------------------------------------- #
def _new_page_ua() -> str:
    return UA


def browser_available() -> bool:
    try:
        from playwright.sync_api import sync_playwright  # noqa: F401
        return True
    except Exception:  # noqa: BLE001
        return False


def _ensure_browser_binary() -> bool:
    """playwright 패키지는 있는데 chromium 실행 파일이 없는 경우 한 번 설치한다.

    CI 처럼 매번 새 환경에서 돌 때, 워크플로우에 설치 단계를 따로 두지 않아도
    브라우저 렌더링 기관을 점검할 수 있게 한다. 설치에 실패하면 False.
    """
    try:
        from playwright.sync_api import sync_playwright
    except Exception:  # noqa: BLE001
        return False

    def can_launch() -> bool:
        try:
            with sync_playwright() as p:
                browser = p.chromium.launch(headless=True, args=["--no-sandbox"])
                browser.close()
            return True
        except Exception:  # noqa: BLE001
            return False

    if can_launch():
        return True
    print("  chromium 실행 파일이 없어 설치를 시도합니다(playwright install)")
    try:
        subprocess.run(
            [sys.executable, "-m", "playwright", "install", "chromium"],
            timeout=600, check=False, capture_output=True,
        )
    except Exception as exc:  # noqa: BLE001
        print(f"  브라우저 설치 실패: {type(exc).__name__}")
    return can_launch()


def browser_fetch_many(targets: list[tuple[str, str]]) -> dict[str, dict]:
    """여러 URL을 한 번의 브라우저 실행으로 렌더링해 HTML을 가져온다.

    자바스크립트 보안 확인(F5·Cloudflare 등)을 통과해야 본문을 얻는 기관은
    일반 HTTP 클라이언트로는 내용을 볼 수 없다. GitHub Actions 에는
    playwright + chromium 을 설치해 두고 이 경로를 쓴다.
    """
    results: dict[str, dict] = {}
    if not targets:
        return results
    if not _ensure_browser_binary():
        for key, url in targets:
            results[key] = {
                "status": None, "final_url": url, "body": b"", "method": "browser",
                "error": "브라우저 실행 환경을 준비하지 못했습니다", "tls_verified": True,
            }
        return results
    from playwright.sync_api import sync_playwright

    with sync_playwright() as p:
        launch = lambda: p.chromium.launch(  # noqa: E731
            headless=True,
            args=["--no-sandbox", "--disable-blink-features=AutomationControlled"],
        )
        browser = launch()
        for key, url in targets:
            best: dict | None = None
            best_text = 0
            for attempt in (1, 2):
                page = None
                try:
                    context = browser.new_context(
                        user_agent=UA, locale="en-US", viewport={"width": 1366, "height": 900},
                    )
                    page = context.new_page()
                    response = page.goto(url, wait_until="domcontentloaded", timeout=30000)
                    # 목록을 뒤늦게 불러오는 사이트(메뉴 글자만으로는 본문이 차지 않는 경우)가 있어
                    # 네트워크가 잠잠해질 때까지 한 번 더 기다린다.
                    try:
                        page.wait_for_load_state("networkidle", timeout=12000)
                    except Exception:  # noqa: BLE001
                        pass
                    # 화면을 스크립트로 채우거나 보안 확인(F5·Cloudflare)을 거치는 사이트는
                    # 본문이 늦게 나타난다. 실제 본문 글자가 400자 이상 잡힐 때까지 기다린다.
                    text_len = 0
                    body = b""
                    for _ in range(20):
                        page.wait_for_timeout(1000)
                        try:
                            body = page.content().encode("utf-8", "ignore")
                        except Exception:  # noqa: BLE001
                            body = b""
                        text_len = len(extract(body)["text"]) if body else 0
                        if text_len >= 400 and not _challenged({"body": body}):
                            break
                    candidate = {
                        "status": response.status if response else 200,
                        "final_url": page.url,
                        "body": body,
                        "method": "browser",
                        "error": None,
                        "tls_verified": True,
                    }
                    if text_len > best_text:
                        best, best_text = candidate, text_len
                    if text_len > 300 and not _challenged(candidate):
                        break
                except Exception as exc:  # noqa: BLE001
                    if best is None:
                        best = {
                            "status": None, "final_url": url, "body": b"", "method": "browser",
                            "error": f"{type(exc).__name__}: {exc}", "tls_verified": True,
                        }
                finally:
                    try:
                        if page is not None:
                            page.close()
                    except Exception:  # noqa: BLE001
                        pass
                    try:
                        if not browser.is_connected():
                            browser = launch()
                    except Exception:  # noqa: BLE001
                        try:
                            browser = launch()
                        except Exception:  # noqa: BLE001
                            break
            results[key] = best or {
                "status": None, "final_url": url, "body": b"", "method": "browser",
                "error": "렌더링 결과를 얻지 못했습니다", "tls_verified": True,
            }
        try:
            browser.close()
        except Exception:  # noqa: BLE001
            pass
    return results


# --------------------------------------------------------------------------- #
# 정규화
# --------------------------------------------------------------------------- #
def _clean(text: str) -> str:
    text = re.sub(r"\u00a0", " ", text or "")
    text = re.sub(r"[ \t\r\f\v]+", " ", text)
    return text.strip()


def extract(body: bytes) -> dict:
    soup = BeautifulSoup(body, "html.parser")
    for tag in soup(["script", "style", "noscript", "template", "svg", "iframe"]):
        tag.decompose()

    title = _clean(soup.title.get_text(" ")) if soup.title else ""
    desc = ""
    meta = soup.find("meta", attrs={"name": re.compile(r"^description$", re.I)})
    if meta and meta.get("content"):
        desc = _clean(meta["content"])
    if not desc:
        og = soup.find("meta", attrs={"property": "og:description"})
        if og and og.get("content"):
            desc = _clean(og["content"])

    heads: list[str] = []
    for h in soup.find_all(["h1", "h2", "h3"]):
        value = _clean(h.get_text(" "))
        if 1 < len(value) <= 200:
            heads.append(value)
    heads = heads[:MAX_HEADINGS]

    for tag in soup(["header", "footer", "nav", "form", "aside"]):
        tag.decompose()

    lines: list[str] = []
    counts: dict[str, int] = {}
    for raw in soup.get_text("\n").split("\n"):
        line = _clean(raw)
        if not line or len(line) < 2:
            continue
        if NOISE.search(line):
            continue
        counts[line] = counts.get(line, 0) + 1
        if counts[line] > 2 and len(line) < 80:
            continue
        lines.append(line)
        if sum(len(x) + 1 for x in lines) > MAX_TEXT:
            break

    text = "\n".join(lines)[:MAX_TEXT]
    return {"title": title, "description": desc, "headings": heads, "text": text}


def sha(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def diff_excerpt(old: str, new: str) -> str:
    if not old or not new:
        return ""
    old_lines, new_lines = old.split("\n"), new.split("\n")
    added: list[str] = []
    removed: list[str] = []
    matcher = difflib.SequenceMatcher(a=old_lines, b=new_lines, autojunk=False)
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag in ("replace", "delete"):
            removed.extend(old_lines[i1:i2])
        if tag in ("replace", "insert"):
            added.extend(new_lines[j1:j2])
    parts = []
    added = [line[:160] for line in added if len(line) >= 20] or [line[:160] for line in added]
    removed = [line[:160] for line in removed if len(line) >= 20] or [line[:160] for line in removed]
    if added:
        parts.append("[추가] " + " / ".join(x for x in added[:MAX_DIFF_LINES] if x))
    if removed:
        parts.append("[삭제] " + " / ".join(x for x in removed[:MAX_DIFF_LINES] if x))
    return "\n".join(parts)[:MAX_DIFF_CHARS]


# --------------------------------------------------------------------------- #
# AI 요약 (Gemma 우선, Gemini 소형 모델 폴백)
# --------------------------------------------------------------------------- #
DEFAULT_MODELS = (
    "gemma-4-31b-it",
    "gemma-4-26b-a4b-it",
    "gemini-3.5-flash-lite",
    "gemini-2.5-flash-lite",
    "gemini-2.0-flash-lite",
)

TOPIC_TAGS = ("인증기준·편람", "면허·규제", "학술·국제회의", "일반·기타")

# API 키가 없을 때도 항목별 주제를 붙일 수 있게 하는 단어 규칙.
TOPIC_RULES = (
    ("인증기준·편람", (
        "accredit", "standard", "criteria", "criterion", "benchmark", "quality code",
        "site visit", "self-study", "self study", "evaluation", "review", "recognition",
        "인증", "기준", "편람", "평가", "자체평가", "질보증",
    )),
    ("면허·규제", (
        "licens", "regist", "regulation", "statutory", "discipline", "disciplinary", "penalt",
        "complaint", "scope of practice", "code of conduct", "renewal", "fee",
        "면허", "등록", "규제", "징계", "처분", "법정", "신고",
    )),
    ("학술·국제회의", (
        "conference", "congress", "forum", "symposium", "seminar", "webinar", "workshop",
        "research", "journal", "call for abstract", "summit", "iso/tc", "who",
        "학술", "학회", "총회", "포럼", "심포지엄", "연구", "논문",
    )),
)


def topic_from_text(*parts: str) -> str:
    """제목·발췌에서 주제 태그를 정한다(규칙 기반, 확신이 없으면 일반·기타)."""
    text = " ".join(p or "" for p in parts).lower()
    best, best_hits = "일반·기타", 0
    for tag, needles in TOPIC_RULES:
        hits = sum(1 for n in needles if n in text)
        if hits > best_hits:
            best, best_hits = tag, hits
    return best


# Gemma 4 는 추론(thinking) 토큰을 항상 함께 생성하고 thinkingBudget=0 을 받지 않는다.
# 출력 한도가 작으면 사고 과정만 잘려 JSON 본문이 사라지므로 넉넉히 준다.
AI_TIMEOUT = 150
AI_RETRY_STATUS = (429, 500, 502, 503, 504)


def gemini(prompt: str, api_key: str, models: list[str], max_tokens: int = 1600) -> tuple[str | None, str | None]:
    """모델을 위에서부터 차례로 시도해 첫 응답을 쓴다(과부하·쿼터 응답은 한 번 재시도)."""
    url_tpl = "https://generativelanguage.googleapis.com/v1beta/models/{}:generateContent"
    payload = {
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {"temperature": 0.2, "maxOutputTokens": max_tokens},
    }
    for model in models:
        for attempt in (1, 2):
            try:
                resp = requests.post(
                    url_tpl.format(model),
                    headers={"x-goog-api-key": api_key, "Content-Type": "application/json"},
                    json=payload,
                    timeout=AI_TIMEOUT,
                )
            except Exception as exc:  # noqa: BLE001
                print(f"  {model}: {type(exc).__name__}: {exc}", file=sys.stderr)
                break
            if resp.status_code == 200:
                data = resp.json()
                candidates = data.get("candidates") or []
                if candidates:
                    parts = candidates[0].get("content", {}).get("parts", [])
                    text = "".join(p.get("text", "") for p in parts).strip()
                    if text:
                        return text, model
                print(f"  {model}: 빈 응답", file=sys.stderr)
                break
            print(f"  {model}: HTTP {resp.status_code}", file=sys.stderr)
            # "high demand"(503) 같은 일시적 응답은 잠깐 쉬었다 같은 모델로 한 번 더.
            if resp.status_code in AI_RETRY_STATUS and attempt == 1:
                time.sleep(5)
                continue
            break
    return None, None


def summarize_change(agency: dict, excerpt: str, api_key: str, models: list[str]) -> tuple[str | None, str | None]:
    prompt = (
        "너는 한의학교육 평가인증기관의 해외 동향을 정리하는 연구 보조원이다.\n"
        "아래는 해외 평가인증기관 공식 웹페이지에서 감지된 변경 내용이다.\n"
        f"기관: {agency['name_ko']} ({agency['acronym']}, {agency['country']})\n"
        f"변경 발췌:\n{excerpt}\n\n"
        "요구사항:\n"
        "- 한국어로 정확히 3줄, 각 줄은 '- '로 시작\n"
        "- 확인된 사실만 쓰고, 추측하거나 없는 내용을 만들지 말 것\n"
        "- 무엇이 바뀌었는지, 교육·인증 기준과 관련해 어떤 의미인지 중심으로\n"
        "- 40자 이내로 짧게"
    )
    text, model = gemini(prompt, api_key, models)
    return _pick_bullets(text, 3), model


def summarize_run(ok: int, total: int, changed: int, errors: int, api_key: str,
                  models: list[str], changed_names: list[str]) -> tuple[str | None, str | None]:
    listing = ", ".join(changed_names[:12]) if changed_names else "없음"
    prompt = (
        "아래는 해외 평가인증기관 주간 자동 점검 결과다. 한국어 3줄로 요약하라.\n"
        f"- 점검 대상 {total}개 기관, 정상 응답 {ok}개, 응답 오류 {errors}개\n"
        f"- 본문 변경 감지 {changed}건: {listing}\n"
        "각 줄은 '- '로 시작하고 45자 이내. 사실만 쓰고 추측하지 말 것."
    )
    text, model = gemini(prompt, api_key, models)
    return _pick_bullets(text, 3), model


# --------------------------------------------------------------------------- #
# 본체
# --------------------------------------------------------------------------- #
def load_previous() -> dict:
    if not STATUS_PATH.exists():
        return {}
    try:
        data = json.loads(STATUS_PATH.read_text(encoding="utf-8"))
        return {row["id"]: row for row in data.get("agencies", [])}
    except Exception:  # noqa: BLE001
        return {}


def load_snapshot(agency_id: str) -> dict | None:
    path = SNAP_DIR / f"{agency_id}.json"
    if not path.exists():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return None


def save_snapshot(agency_id: str, payload: dict) -> None:
    SNAP_DIR.mkdir(parents=True, exist_ok=True)
    (SNAP_DIR / f"{agency_id}.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8"
    )


def humanize_error(status: int | None, err: str | None) -> str:
    """기술적 오류 문자열을 화면에 보여 줄 한국어 한 줄로 바꾼다.

    기관이 자동 접속을 막은 경우에도 원인을 단정하지 않고 “접속 제한으로 직접
    확인 필요”로 통일해 안내한다.
    """
    text = (err or "").lower()
    if status and 400 <= status < 500:
        return {
            401: "접속 제한으로 직접 확인 필요(401)",
            403: "접속 제한으로 직접 확인 필요(403)",
            404: "페이지를 찾을 수 없습니다(404)",
            429: "요청이 많아 응답이 제한되었습니다 — 직접 확인 필요(429)",
        }.get(status, f"서버가 요청을 거부했습니다({status}) — 직접 확인 필요")
    if status and status >= 500:
        return f"서버 오류가 발생했습니다({status}) — 직접 확인 필요"
    if status and 200 <= status < 300:
        return "접속 제한 응답을 받았습니다 — 직접 확인 필요"
    if "could not resolve" in text or "name or service not known" in text:
        return "도메인 주소를 찾지 못했습니다(사이트 이전·폐쇄 가능)"
    if "timed out" in text or "timeout" in text:
        return "응답이 없습니다(시간 초과) — 직접 확인 필요"
    if "http/2" in text or "stream" in text or "reset" in text:
        return "서버가 연결을 끊었습니다 — 직접 확인 필요"
    if "ssl" in text or "certificate" in text:
        return "보안 인증서 문제로 접속하지 못했습니다"
    return "응답을 받지 못했습니다 — 직접 확인 필요"


def check_one(agency: dict, now_iso: str, prev_row: dict | None,
              prefetched: dict | None = None) -> dict:
    target_url = agency.get("fetch_url") or agency["url"]
    if prefetched is not None:
        result = prefetched
    elif agency.get("fetch_mode") == "browser":
        result = {
            "status": None, "final_url": target_url, "body": b"", "method": "browser",
            "error": "브라우저 렌더링을 사용할 수 없습니다", "tls_verified": True,
        }
    else:
        result = fetch_with_retry(target_url)
        # 기본 주소가 서버 오류로 막힌 경우 대체 주소(대개 영문·서브 페이지)를 이어서 시도한다.
        if not _usable(result):
            for alt in agency.get("fetch_urls") or []:
                if alt == target_url:
                    continue
                alternative = fetch_with_retry(alt)
                if _usable(alternative):
                    result = alternative
                    target_url = alt
                    break
    status = result["status"]
    ok = _usable(result)
    row = {
        "id": agency["id"],
        "name_ko": agency["name_ko"],
        "name_en": agency["name_en"],
        "acronym": agency["acronym"],
        "former_acronym": agency.get("former_acronym"),
        "country": agency["country"],
        "region": agency["region"],
        "field": agency["field"],
        "role": agency["role"],
        "group": agency["group"],
        "url": agency["url"],
        "fetch_url": target_url,
        "alt_url": agency.get("alt_url"),
        "alt_label": agency.get("alt_label"),
        "access_note_ko": agency.get("access_note_ko"),
        "fetch_note_ko": agency.get("fetch_note_ko"),
        "note_ko": agency["note_ko"],
        "watch": agency.get("watch", []),
        "geo": agency.get("geo"),
        "manual_hint_ko": agency.get("manual_hint_ko"),
        "founded": agency.get("founded"),
        "accredits_ko": agency.get("accredits_ko"),
        "cycle_ko": agency.get("cycle_ko"),
        "standards_ko": agency.get("standards_ko"),
        "scope_ko": agency.get("scope_ko"),
        "topic_tag": agency.get("topic_tag"),
        "checked_at": now_iso,
        "http_status": status,
        "final_url": result["final_url"],
        "method": result["method"],
        "tls_verified": result.get("tls_verified", True),
        "state": "ok" if ok else "error",
        "blocked": bool(status in (401, 403, 429, 503)) or (not ok and _challenged(result)),
        "empty_page": False,
        "error": None if ok else (
            "접속 제한(확인 요구) 페이지가 반환되어 본문을 얻지 못했습니다" if _challenged(result)
            else (result["error"] or f"HTTP {status}")
        ),
        "error_ko": None if ok else (
            "접속 제한으로 직접 확인 필요" if _challenged(result)
            else humanize_error(status, result["error"])
        ),
        "title": "",
        "core_hash": None,
        "text_hash": None,
        "changed": False,
        "minor_changed": False,
        "first_seen": (prev_row or {}).get("first_seen") or now_iso,
        "last_ok_at": (prev_row or {}).get("last_ok_at") or None,
        "last_changed_at": (prev_row or {}).get("last_changed_at") or None,
        "change_count": (prev_row or {}).get("change_count", 0) or 0,
        "content_chars": 0,
        "summary_ko": None,
        "summary_model": None,
        "excerpt": "",
        "baseline": False,
        "updates": None,
        "manual": [],
        "keywords": [],
    }

    if not ok:
        # 직전 정상 스냅샷을 유지해 다음 점검에서 비교 기준을 잃지 않게 한다.
        snap = load_snapshot(agency["id"])
        if snap:
            row["core_hash"] = snap.get("core_hash")
            row["text_hash"] = snap.get("text_hash")
            row["title"] = snap.get("title", "")
        return row

    page = extract(result["body"])
    text = page["text"]
    challenge = bool(CHALLENGE.search(f"{page['title']} {text[:400]}"))
    if len(text) < 200 or challenge:
        # 화면을 자바스크립트로 그리거나 확인 페이지를 돌려준 경우: 이전 정상
        # 스냅샷을 보존하고 오류로 기록한다(비교 기준을 망가뜨리지 않기 위해).
        row["state"] = "error"
        row["blocked"] = challenge
        row["empty_page"] = len(text) < 200
        row["title"] = page["title"] or (prev_row or {}).get("title", "")
        row["error"] = (
            "접속 제한(확인 요구) 페이지가 반환되어 본문을 얻지 못했습니다" if challenge
            else "본문 텍스트를 얻지 못했습니다(자바스크립트 렌더링 의심)"
        )
        row["error_ko"] = (
            "접속 제한으로 직접 확인 필요" if challenge
            else "본문을 받지 못했습니다 — 직접 확인 필요"
        )
        snap = load_snapshot(agency["id"])
        if snap:
            row["core_hash"] = snap.get("core_hash")
            row["text_hash"] = snap.get("text_hash")
        return row

    core_blob = "\n".join([page["title"], page["description"], *page["headings"]])
    core_hash = sha(core_blob)
    text_hash = sha(page["text"])
    row.update(
        title=page["title"] or (prev_row or {}).get("title", ""),
        core_hash=core_hash,
        text_hash=text_hash,
        last_ok_at=now_iso,
        content_chars=len(page["text"]),
    )

    snap = load_snapshot(agency["id"])
    if snap is None:
        row["baseline"] = True
    else:
        if snap.get("core_hash") and snap["core_hash"] != core_hash:
            row["changed"] = True
            row["excerpt"] = diff_excerpt(snap.get("text", ""), page["text"])
        elif snap.get("text_hash") and snap["text_hash"] != text_hash:
            row["minor_changed"] = True

    if row["changed"]:
        row["change_count"] = int(row["change_count"]) + 1
        row["last_changed_at"] = now_iso

    save_snapshot(
        agency["id"],
        {
            "title": row["title"],
            "description": page["description"],
            "core_hash": core_hash,
            "text_hash": text_hash,
            "fetched_at": now_iso,
            "final_url": result["final_url"],
            "text": page["text"],
        },
    )
    return row


# --------------------------------------------------------------------------- #
# 공지·뉴스 수집
# --------------------------------------------------------------------------- #
def summarize_update(agency: dict, item: dict, api_key: str, models: list[str]) -> tuple[str | None, str | None, str | None]:
    """공지·뉴스 한 건의 한국어 1~2문장 요약과 주제 태그를 만든다."""
    prompt = (
        "너는 전통·보완대체의학 교육 평가인증기관의 해외 동향을 정리하는 연구 보조원이다.\n"
        f"기관: {agency['name_ko']} ({agency['acronym']}, {agency['country']})\n"
        f"자료 제목: {item.get('title')}\n"
        f"게시일: {item.get('date') or '미상'}\n"
        f"본문 발췌: {(item.get('snippet') or '')[:700]}\n\n"
        "다음 형식의 JSON 하나만 출력하라. 다른 글·설명은 쓰지 말 것.\n"
        '{"summary_ko": "한국어 1~2문장(합쳐서 120자 이내)", "topic_tag": "' + "|".join(TOPIC_TAGS) + '"' + "}\n"
        "- 확인된 사실만 쓰고 추측하거나 없는 내용을 만들지 말 것\n"
        "- 교육·인증 기준, 면허·등록 규제와 관련된 내용이면 그 점을 짚을 것\n"
        "- topic_tag 는 반드시 지정된 네 가지 중 하나"
    )
    text, model = gemini(prompt, api_key, models)
    if not text:
        return None, None, None
    summary, tag = _parse_summary_json(text)
    if not summary:
        # 추론 모델이 JSON 대신 사고 과정만 남긴 경우, 영문 사고 과정을 요약으로 쓰지 않는다.
        fallback = _clean_one_line(text)
        summary = fallback if _has_hangul(fallback) else None
    return summary or None, tag, model


def _has_hangul(text: str) -> bool:
    return bool(re.search(r"[가-힣]", text or ""))


def _pick_bullets(text: str, limit: int = 3) -> str | None:
    """추론 모델이 사고 과정을 함께 출력해도 '- '로 시작하는 최종 요약 줄만 고른다."""
    bullets = []
    for line in (text or "").splitlines():
        line = re.sub(r"^\s*[-*•]\s*", "- ", line).strip()
        if line.startswith("- ") and _has_hangul(line):
            bullets.append(line)
    if bullets:
        return "\n".join(bullets[:limit])
    plain = _clean_one_line(text)
    return plain if _has_hangul(plain) else None


def _clean_one_line(text: str) -> str:
    text = re.sub(r"```[a-z]*", "", text or "").strip()
    text = re.sub(r"^[\s\-*•]+", "", text)
    text = re.sub(r"\s+", " ", text)
    return text[:240].strip()


def _parse_summary_json(text: str) -> tuple[str | None, str | None]:
    """모델 응답에서 JSON 을 골라낸다(코드 불록·군더더기·사고 과정 허용).

    Gemma 4 는 사고 과정을 본문에 함께 출력하므로, 앞쪽 사고 과정의 괄호와
    섞이지 않게 단순 객체({...})를 뒤에서부터 훑어 마지막 정답 JSON 을 쓴다.
    """
    raw = (text or "").strip()
    raw = re.sub(r"```(?:json)?", "", raw).replace("```", "")
    candidates = list(re.finditer(r"\{[^{}]*\}", raw))
    ordered = [m.group(0) for m in reversed(candidates)]
    ordered.append(raw)
    for candidate in ordered:
        try:
            data = json.loads(candidate)
        except Exception:  # noqa: BLE001
            continue
        if not isinstance(data, dict):
            continue
        summary = _clean_one_line(str(data.get("summary_ko") or data.get("summary") or ""))
        tag = str(data.get("topic_tag") or data.get("topic") or "").strip()
        tag = next((t for t in TOPIC_TAGS if t in tag), None)
        if summary or tag:
            return summary or None, tag
    return None, None


def load_seen() -> dict:
    """기관별로 지금까지 목록에서 본 항목의 열쇠(URL·제목) 모음."""
    if not SEEN_PATH.exists():
        return {}
    try:
        data = json.loads(SEEN_PATH.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return {}
    return data if isinstance(data, dict) else {}


def save_seen(seen: dict) -> None:
    SEEN_PATH.parent.mkdir(parents=True, exist_ok=True)
    SEEN_PATH.write_text(json.dumps(seen, ensure_ascii=False, indent=0, sort_keys=True), encoding="utf-8")


def filter_seen(seen: dict, agency_id: str, fresh: list[dict]) -> list[dict]:
    """예전에 이미 목록에서 본 항목은 '새 소식'에서 뺈다(목록 창이 밀리며 다시 올라온 경우)."""
    known = set(seen.get(agency_id) or [])
    return [i for i in fresh if not (set(newsfeed._item_keys(i)) & known)]


def remember_items(seen: dict, agency_id: str, items: list[dict]) -> None:
    keys = list(seen.get(agency_id) or [])
    have = set(keys)
    for item in items:
        for key in newsfeed._item_keys(item):
            if key not in have:
                have.add(key)
                keys.append(key)
    seen[agency_id] = keys[-SEEN_LIMIT_PER_AGENCY:]


def _recent_enough(value: str | None, now: datetime | None = None) -> bool:
    """게시일이 '새 소식'으로 기록할 만큼 최근인지 판단한다.

    - 날짜가 없으면(None) 비교할 수 없으므로 새로 나타난 것으로 본다(기준선 이후 진짜 새 글).
    - 오래된 날짜(기본 60일 밖)는 목록 구성이 바뀌며 다시 보인 것일 뿐이므로 새 소식에서 뺀다.
    - 앞선 날짜(전시 기한·행사일 등)는 오늘 기준으로 유효한 알림이므로 최근으로 본다.
    """
    if not value:
        return True
    try:
        day = datetime.strptime(str(value)[:10], "%Y-%m-%d").date()
    except Exception:  # noqa: BLE001
        return True
    today = (now or datetime.now(KST)).date()
    return (today - timedelta(days=FRESH_MAX_AGE_DAYS)) <= day <= (today + timedelta(days=FRESH_MAX_AGE_DAYS))


def check_news(agency: dict, now_iso: str, prev_row: dict | None, prefetched: dict | None,
               api_key: str, models: list[str], curated: dict | None) -> dict | None:
    """기관의 공지·뉴스 페이지에서 최근 항목과 요약을 만든다."""
    cfg = agency.get("news")
    if not cfg:
        return None
    url = cfg["url"]
    if prefetched is not None:
        result = prefetched
    elif cfg.get("browser"):
        result = {"status": None, "final_url": url, "body": b"", "method": "browser",
                  "error": "브라우저 렌더링을 사용할 수 없습니다", "tls_verified": True}
    else:
        result = fetch_with_retry(url)

    ok = _usable(result)
    out = {
        "url": url,
        "label": cfg.get("label") or "공지·뉴스",
        "checked_at": now_iso,
        "http_status": result.get("status"),
        "method": result.get("method"),
        "state": "ok" if ok else "error",
        "error_ko": None if ok else humanize_error(result.get("status"), result.get("error")),
        "hash": None,
        "items": [],
        "fresh": [],
        "baseline": False,
    }
    if not ok:
        previous = (prev_row or {}).get("updates") or {}
        out["items"] = previous.get("items") or []
        return out

    items, how = newsfeed.extract(result["body"], result["final_url"], cfg, agency["name_ko"])
    if items and (cfg.get("order") or "").lower() == "asc":
        # 오래된 글이 위에 오는 게시판(인도 NCISM 등)은 뒤에서 최신 항목을 고른다.
        items = list(reversed(items))
    out["method"] = how
    out["hash"] = sha(newsfeed.page_signature(result["body"]))

    previous_items = ((prev_row or {}).get("updates") or {}).get("items") or []
    # 사이트 이름·메뉴가 제목으로 잡힌 항목은 버린다.
    names = {agency["acronym"], agency["name_en"], agency["name_ko"], agency.get("former_acronym") or ""}
    names = {re.sub(r"\W+", "", n.lower()) for n in names if n}
    items = [i for i in items if re.sub(r"\W+", "", (i.get("title") or "").lower()) not in names]

    items = newsfeed.merge_cache(previous_items, items)
    newsfeed.apply_curated(items, curated)
    out["baseline"] = not previous_items
    fresh = [] if out["baseline"] else newsfeed.new_items(previous_items, items)
    # 목록에 새로 나타났더라도 게시일이 오래된 항목은 '새 소식'이 아니다.
    # (예: 인도 AYUSH 목록의 상위 6건 창이 바뀌며 11개월 전 공지가 다시 들어온 경우)
    dropped = [i for i in fresh if not _recent_enough(i.get("date"))]
    if dropped:
        fresh = [i for i in fresh if _recent_enough(i.get("date"))]
        print(f"  오래된 게시일 제외: {agency['id']} {len(dropped)}건 "
              + ", ".join(str(i.get("date")) for i in dropped[:4]))

    if api_key:
        budget = 10
        for item in items:
            if budget <= 0:
                break
            if item.get("summary_ko") or item.get("summary_src") == "gemini-miss":
                continue
            text, tag, _model = summarize_update(agency, item, api_key, models)
            if text:
                item["summary_ko"] = text
                item["summary_src"] = "gemma"
                item["summary_model"] = _model
                print(f"  요약: {agency['id']} ({_model})")
                if tag:
                    item["topic_tag"] = tag
                budget -= 1
            else:
                item["summary_src"] = "gemini-miss"

    for item in items:
        if not item.get("url"):
            item["url"] = cfg["url"]
        if not item.get("summary_ko"):
            excerpt = newsfeed.fallback_summary(item)
            # 발췌가 제목과 같은 글자면 카드에서 두 번 읽히므로 생략한다.
            excerpt = re.sub(r"^(?:#[^\s]+\s+)+", "", excerpt)
            t_norm = re.sub(r"\W+", "", (item.get("title") or "").lower())
            e_norm = re.sub(r"\W+", "", excerpt.lower())
            if excerpt and t_norm and (e_norm == t_norm or (e_norm.startswith(t_norm) and len(e_norm) - len(t_norm) < 40)):
                excerpt = ""
            item["summary_ko"] = excerpt
            item["summary_src"] = "auto" if excerpt else ""
        if not item.get("topic_tag"):
            item["topic_tag"] = topic_from_text(item.get("title"), item.get("summary_ko"))
        item.pop("snippet_full", None)

    for item in items:
        newsfeed.ensure_title_ko(item)

    out["items"] = items
    out["fresh"] = fresh
    return out


def resolve_topic(agency: dict, items: list[dict]) -> str:
    """기관의 주제 태그: 카타로그 지정값 우선, 없으면 최근 항목의 다수 태그."""
    fixed = (agency.get("topic_tag") or "").strip()
    if fixed in TOPIC_TAGS:
        return fixed
    counts: dict[str, int] = {}
    for item in items or []:
        tag = item.get("topic_tag")
        if tag in TOPIC_TAGS:
            counts[tag] = counts.get(tag, 0) + 1
    if counts:
        return max(counts.items(), key=lambda kv: kv[1])[0]
    return topic_from_text(agency.get("name_ko"), agency.get("role"), agency.get("note_ko"))

def pick_summary(row: dict, curated: dict | None) -> tuple[str | None, str | None]:
    """대표 요약과 그 출처(kind)를 고른다: manual > item > page."""
    manual = row.get("manual") or []
    if manual and manual[0].get("summary_ko"):
        return manual[0]["summary_ko"], "manual"
    items = ((row.get("updates") or {}).get("items")) or []
    for item in items:
        if item.get("summary_src") in ("curated", "gemini", "gemma", "cached") and item.get("summary_ko"):
            return item["summary_ko"], "item"
    if curated and curated.get("page_summary"):
        return curated["page_summary"], "page"
    for item in items:
        if item.get("summary_ko"):
            return item["summary_ko"], "item"
    return None, None


def fallback_digest(rows: list[dict]) -> str:
    total = len(rows)
    ok = sum(1 for r in rows if r["state"] == "ok")
    fresh_pairs = [(r, item) for r in rows for item in ((r.get("updates") or {}).get("fresh") or [])]
    baseline_rows = [r for r in rows if (r.get("updates") or {}).get("baseline")
                     and (r.get("updates") or {}).get("state") == "ok"]
    lines = [f"점검 대상 {total}개 기관 중 {ok}개 정상 확인, 자동 확인 불가 {total - ok}개."]
    if not fresh_pairs and baseline_rows:
        lines.append(f"공지·뉴스 페이지 {len(baseline_rows)}곳의 최신 항목을 새로 정리했습니다.")
        latest = None
        for row in baseline_rows:
            for item in ((row.get("updates") or {}).get("items") or [])[:1]:
                if item.get("date") and (latest is None or item["date"] > latest[1]["date"]):
                    latest = (row, item)
        if latest and latest[1].get("summary_ko"):
            lines.append(f"가장 최근: {latest[0]['name_ko']} — {latest[1]['summary_ko'][:90]}")
    elif fresh_pairs:
        names = []
        for row, _item in fresh_pairs:
            if row["name_ko"] not in names:
                names.append(row["name_ko"])
        lines.append(f"새로 게시된 공지·뉴스 {len(fresh_pairs)}건 — " + ", ".join(names[:6])
                     + (" 외" if len(names) > 6 else ""))
        newest = max(fresh_pairs, key=lambda p: (p[1].get("date") or ""))
        item = newest[1]
        if item.get("summary_src") in ("curated", "gemini", "cached") and item.get("summary_ko"):
            lines.append(f"가장 최근: {newest[0]['name_ko']} — {item['summary_ko'][:90]}")
    else:
        lines.append("이번 점검에서는 새로 게시된 공지·뉴스가 확인되지 않았습니다.")
    blocked = [r for r in rows if r["state"] != "ok"]
    if blocked:
        lines.append("자동 확인이 막힌 기관: " + ", ".join(r["acronym"] for r in blocked) + " — 직접 확인이 필요합니다.")
    return "\n".join(lines)


def rebuild() -> int:
    """네트워크 점검 없이 수동 기록·검토 요약을 반영해 status.json 을 다시 만든다."""
    if not STATUS_PATH.exists():
        print("status.json 이 없습니다. 먼저 전체 점검을 실행하세요.")
        return 1
    data = json.loads(STATUS_PATH.read_text(encoding="utf-8"))
    catalog = json.loads(CATALOG_PATH.read_text(encoding="utf-8"))
    agencies = {a["id"]: a for a in catalog["agencies"]}
    curated_all = newsfeed.load_curated(CURATED_PATH)
    for row in data["agencies"]:
        agency = agencies.get(row["id"])
        if not agency:
            continue
        # 카타로그의 기관 정보(설립·인증 대상·주기·기준)를 지난 점검 결과에도 반영한다.
        for key in ("founded", "accredits_ko", "cycle_ko", "standards_ko", "scope_ko"):
            if agency.get(key):
                row[key] = agency[key]
        row["manual"] = newsfeed.load_manual(MANUAL_DIR / f"{row['id']}.json")
        curated = curated_all.get(row["id"])
        items = ((row.get("updates") or {}).get("items")) or []
        newsfeed.apply_curated(items, curated)
        row["keywords"] = newsfeed.keywords_for(items, curated, agency.get("watch", []))
        row["summary_ko"], row["summary_kind"] = pick_summary(row, curated)
        row["topic_tag"] = resolve_topic(agency, items)
    data["summary"]["manual"] = sum(len(r.get("manual") or []) for r in data["agencies"])
    data["summary"]["summaries"] = sum(1 for r in data["agencies"] if r.get("summary_ko"))
    STATUS_PATH.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"수동 기록 반영 완료: {STATUS_PATH.relative_to(ROOT)}")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="해외 평가인증기관 변경 모니터링")
    parser.add_argument("--only", help="쉼표로 구분한 기관 id 만 점검")
    parser.add_argument("--limit", type=int, help="앞에서부터 N개만 점검")
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument("--no-summary", action="store_true", help="Gemini 요약 생략")
    parser.add_argument("--no-browser", action="store_true",
                        help="브라우저 렌더링을 쓰지 않는다(자바스크립트 사이트는 수동 확인으로 남김)")
    parser.add_argument("--rebuild", action="store_true",
                        help="네트워크 점검 없이 수동 확인 기록과 검토 요약만 반영해 다시 만든다")
    args = parser.parse_args()

    if args.rebuild:
        return rebuild()

    catalog = json.loads(CATALOG_PATH.read_text(encoding="utf-8"))
    agencies = catalog["agencies"]
    if args.only:
        wanted = {x.strip() for x in args.only.split(",") if x.strip()}
        agencies = [a for a in agencies if a["id"] in wanted]
    if args.limit:
        agencies = agencies[: args.limit]

    now = datetime.now(KST)
    now_iso = now.isoformat(timespec="seconds")
    previous = load_previous()

    print(f"[{now_iso}] 점검 대상 {len(agencies)}개 기관")

    # 자바스크립트로 화면을 그리는 기관은 브라우저로 먼저 본문을 받아 둔다.
    browser_targets = [(a["id"], a.get("fetch_url") or a["url"])
                       for a in agencies if a.get("fetch_mode") == "browser"]
    rendered: dict[str, dict] = {}
    if browser_targets and not args.no_browser:
        if browser_available():
            print(f"  브라우저 렌더링 {len(browser_targets)}개: "
                  + ", ".join(key for key, _ in browser_targets))
            rendered = browser_fetch_many(browser_targets)
        else:
            print("  Playwright 미설치 — 브라우저 렌더링 대상은 수동 확인으로 기록")

    with ThreadPoolExecutor(max_workers=max(1, args.workers)) as pool:
        rows = list(pool.map(
            lambda a: check_one(a, now_iso, previous.get(a["id"]), rendered.get(a["id"])),
            agencies,
        ))

    ok = sum(1 for r in rows if r["state"] == "ok")
    errors = len(rows) - ok
    changed_rows = [r for r in rows if r["changed"]]

    api_key = "" if args.no_summary else os.environ.get("GEMINI_API_KEY", "").strip()
    models = [m.strip() for m in os.environ.get("GEMINI_MODEL", "").split(",") if m.strip()] or list(DEFAULT_MODELS)
    digest = None
    digest_model = None

    if api_key:
        for row in changed_rows:
            text, model = summarize_change(row, row["excerpt"] or row["title"], api_key, models)
            row["summary_ko"], row["summary_model"] = text, model
            print(f"  요약 생성: {row['id']} ({model if text else '실패'})")

    # ------------------------------------------------------------------ #
    # 공지·뉴스 페이지 점검 (최근 항목 + 한국어 요약)
    # ------------------------------------------------------------------ #
    curated_all = newsfeed.load_curated(CURATED_PATH)
    news_browser_targets = [
        (f"{a['id']}::news", a["news"]["url"])
        for a in agencies if (a.get("news") or {}).get("browser")
    ]
    rendered_news: dict[str, dict] = {}
    if news_browser_targets and not args.no_browser:
        if browser_available():
            print("  브라우저 렌더링(공지·뉴스) " + str(len(news_browser_targets)) + "개: "
                  + ", ".join(key.replace("::news", "") for key, _ in news_browser_targets))
            rendered_news = browser_fetch_many(news_browser_targets)

    def _news(agency_row: dict) -> dict | None:
        agency = agency_row
        return check_news(
            agency, now_iso, previous.get(agency["id"]),
            rendered_news.get(f"{agency['id']}::news"), api_key, models,
            curated_all.get(agency["id"]),
        )

    with ThreadPoolExecutor(max_workers=max(1, args.workers)) as pool:
        news_rows = list(pool.map(_news, agencies))

    seen = load_seen()

    for row, news in zip(rows, news_rows):
        if news:
            # 목록 창이 밀리며 예전에 본 항목이 다시 올라온 경우는 새 소식이 아니다.
            news["fresh"] = filter_seen(seen, row["id"], news.get("fresh") or [])
            remember_items(seen, row["id"], news.get("items") or [])
        row["updates"] = news
        # 이번 점검에서 새 소식이나 본문 변경이 있었는지(대시보드 ‘이번 주 신규 변동’ 표시용).
        row["is_new_this_run"] = bool(row.get("changed") or (news or {}).get("fresh"))
        agency = next(a for a in agencies if a["id"] == row["id"])
        row["manual"] = newsfeed.load_manual(MANUAL_DIR / f"{row['id']}.json")
        items = (news or {}).get("items") or []
        row["keywords"] = newsfeed.keywords_for(items, curated_all.get(row["id"]), agency.get("watch", []))
        row["summary_ko"], row["summary_kind"] = pick_summary(row, curated_all.get(row["id"]))
        row["topic_tag"] = resolve_topic(agency, items)

    news_ok = sum(1 for r in rows if (r.get("updates") or {}).get("state") == "ok")
    # 다음 점검에서 '이미 본 항목'을 가려낼 수 있게 이번에 본 항목을 기록한다.
    save_seen(seen)
    fresh_pairs = [(r, i) for r in rows for i in ((r.get("updates") or {}).get("fresh") or [])]
    print(f"  공지·뉴스 확인 {news_ok}/{len(rows)}개, 새 항목 {len(fresh_pairs)}건")

    digest = digest if api_key else None
    if api_key and changed_rows:
        digest, digest_model = summarize_run(
            ok, len(rows), len(changed_rows), errors, api_key, models,
            [r["name_ko"] for r in changed_rows],
        )
    if not digest:
        digest, digest_model = fallback_digest(rows), None
    if not api_key:
        print("  GEMINI_API_KEY 없음 — 검토된 한국어 요약과 원문 발췌로 대체")

    # 변경 이력 누적(본문 변경 + 새 공지·뉴스)
    CHANGES_PATH.parent.mkdir(parents=True, exist_ok=True)
    with CHANGES_PATH.open("a", encoding="utf-8") as fp:
        for row in changed_rows:
            fp.write(json.dumps({
                "checked_at": row["checked_at"],
                "id": row["id"],
                "name_ko": row["name_ko"],
                "acronym": row["acronym"],
                "country": row["country"],
                "kind": "page",
                "excerpt": row["excerpt"][:600],
                "summary_ko": row["summary_ko"],
                "url": row["url"],
            }, ensure_ascii=False) + "\n")
        for row, item in fresh_pairs:
            fp.write(json.dumps({
                "checked_at": row["checked_at"],
                "id": row["id"],
                "name_ko": row["name_ko"],
                "acronym": row["acronym"],
                "country": row["country"],
                "kind": "news",
                "date": item.get("date"),
                "excerpt": item.get("title", "")[:200],
                "title_ko": item.get("title_ko"),
                "summary_ko": item.get("summary_ko") or item.get("title"),
                "url": item.get("url") or row["url"],
            }, ensure_ascii=False) + "\n")

    history: list[dict] = []
    if CHANGES_PATH.exists():
        for line in CHANGES_PATH.read_text(encoding="utf-8").splitlines()[-CHANGE_HISTORY_LIMIT:]:
            try:
                history.append(json.loads(line))
            except Exception:  # noqa: BLE001
                continue
        history.reverse()

    # 신규 변동(새 공지·뉴스 + 본문 변경)을 따로 모아 둔다.
    # 다른 자동화(check.sh 등)가 status.json 하나로 읽을 수 있도록 최상위에 고정 필드로 둔다.
    fresh_items_payload = [
        {
            "id": row["id"],
            "acronym": row["acronym"],
            "name_ko": row["name_ko"],
            "country": row["country"],
            "date": item.get("date"),
            "title": item.get("title"),
            "title_ko": item.get("title_ko"),
            "url": item.get("url") or row["url"],
            "summary_ko": item.get("summary_ko") or item.get("title"),
        }
        for row, item in fresh_pairs
    ]
    changed_pages_payload = [
        {"id": row["id"], "acronym": row["acronym"], "name_ko": row["name_ko"],
         "url": row["url"], "summary_ko": row.get("summary_ko")}
        for row in changed_rows
    ]
    new_count = len(fresh_items_payload) + len(changed_pages_payload)

    payload = {
        "generated_at": now_iso,
        "generated_at_utc": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "cadence": "매주 월요일 09:00 (KST)",
        "cadence_cron": "0 0 * * 1",
        "run_id": os.environ.get("GITHUB_RUN_ID"),
        "run_url": (
            f"https://github.com/{os.environ['GITHUB_REPOSITORY']}/actions/runs/{os.environ['GITHUB_RUN_ID']}"
            if os.environ.get("GITHUB_REPOSITORY") and os.environ.get("GITHUB_RUN_ID") else None
        ),
        "repo": os.environ.get("GITHUB_REPOSITORY", "beanalogue/kikom-global-monitor"),
        "catalog_version": catalog.get("catalog_version"),
        "basis": catalog.get("basis"),
        "summary": {
            "total": len(rows),
            "ok": ok,
            "error": errors,
            "blocked": sum(1 for r in rows if r["blocked"]),
            "changed": len(changed_rows),
            "minor_changed": sum(1 for r in rows if r["minor_changed"]),
            "baseline": sum(1 for r in rows if r["baseline"]),
            "summaries": sum(1 for r in rows if r["summary_ko"]),
            "news_ok": news_ok,
            "new_items": len(fresh_pairs),
            "manual": sum(len(r.get("manual") or []) for r in rows),
        },
        "digest_ko": digest,
        "digest_model": digest_model,
        "new_count": new_count,
        "latest_run_new_count": new_count,
        "news_new_count": len(fresh_items_payload),
        "page_change_count": len(changed_pages_payload),
        "new_items": fresh_items_payload,
        "changed_pages": changed_pages_payload,
        "agencies": rows,
    }

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    STATUS_PATH.write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")
    CHANGES_JSON_PATH.write_text(json.dumps(history, ensure_ascii=False, indent=1), encoding="utf-8")

    print(
        f"완료: 정상 {ok}/{len(rows)}, 오류 {errors}, 변경 {len(changed_rows)}, "
        f"요약 {payload['summary']['summaries']} → {STATUS_PATH.relative_to(ROOT)}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
