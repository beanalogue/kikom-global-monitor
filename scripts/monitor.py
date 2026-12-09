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
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path

import requests
from bs4 import BeautifulSoup

ROOT = Path(__file__).resolve().parents[1]
CATALOG_PATH = ROOT / "catalog" / "agencies.json"
SNAP_DIR = ROOT / "data" / "snapshots"
CHANGES_PATH = ROOT / "data" / "changes.jsonl"
OUT_DIR = ROOT / "docs" / "data"
STATUS_PATH = OUT_DIR / "status.json"
CHANGES_JSON_PATH = OUT_DIR / "changes.json"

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
TIMEOUT = 30
MAX_TEXT = 40000
MAX_HEADINGS = 120
MAX_DIFF_LINES = 14
MAX_DIFF_CHARS = 1200

NOISE = re.compile(
    r"(?i)^(©|copyright\b|all rights reserved|무단 ?전재|이용약관|개인정보 ?처리방침$"
    r"|accept all|we use cookies|this site uses cookies|skip to (main )?content$)"
)
CHANGE_HISTORY_LIMIT = 60
CHALLENGE = re.compile(
    r"(?i)(just a moment|browser verification|checking your browser|attention required"
    r"|enable javascript and cookies|cf-chl|ddos protection|are you a robot)"
)


# --------------------------------------------------------------------------- #
# 수집
# --------------------------------------------------------------------------- #
def _requests_get(url: str) -> dict:
    tls_verified = True
    try:
        r = requests.get(url, headers=HEADERS, timeout=TIMEOUT, allow_redirects=True)
    except requests.exceptions.SSLError:
        # 일부 정부·기관 사이트는 중간 인증서가 빠져 브라우저 외 클라이언트에서
        # 체인이 끊긴다. 점검 목적의 본문 수집에 한해 검증을 건너뛰고 표시를 남긴다.
        tls_verified = False
        try:
            r = requests.get(url, headers=HEADERS, timeout=TIMEOUT, allow_redirects=True, verify=False)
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


def _curl_get(url: str) -> dict:
    """curl 폴백.

    일부 기관(WAF)은 TLS 지문으로 파이썬 클라이언트를 끊는다. curl 은 통과하는
    경우가 있어 두 번째 경로로 사용한다(TLS 1.2 제한까지 한 번 더 시도).
    """
    if not shutil.which("curl"):
        return {"status": None, "final_url": url, "body": b"", "method": "curl",
                "error": "curl not installed", "tls_verified": True}
    last: dict = {"status": None, "final_url": url, "body": b"", "method": "curl",
                  "error": "curl failed", "tls_verified": True}
    for extra in ([], ["--tls-max", "1.2"]):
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


def fetch(url: str) -> dict:
    first = _requests_get(url)
    if first["status"] and first["status"] < 400 and first["body"]:
        return first
    second = _curl_get(url)
    if second["status"] and second["status"] < 400 and second["body"]:
        second["error"] = None
        return second
    if second["status"] and not first["status"]:
        return second
    return first if first["status"] else second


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
# Gemini 요약 (선택)
# --------------------------------------------------------------------------- #
DEFAULT_MODELS = (
    "gemini-3.5-flash-lite",
    "gemini-3-flash-lite",
    "gemini-2.5-flash-lite",
    "gemini-2.0-flash-lite",
)


def gemini(prompt: str, api_key: str, models: list[str], max_tokens: int = 400) -> tuple[str | None, str | None]:
    url_tpl = "https://generativelanguage.googleapis.com/v1beta/models/{}:generateContent"
    payload = {
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {"temperature": 0.2, "maxOutputTokens": max_tokens},
    }
    for model in models:
        try:
            resp = requests.post(
                url_tpl.format(model),
                headers={"x-goog-api-key": api_key, "Content-Type": "application/json"},
                json=payload,
                timeout=90,
            )
            if resp.status_code == 200:
                data = resp.json()
                candidates = data.get("candidates") or []
                if candidates:
                    parts = candidates[0].get("content", {}).get("parts", [])
                    text = "".join(p.get("text", "") for p in parts).strip()
                    if text:
                        return text, model
            else:
                print(f"  gemini {model}: HTTP {resp.status_code}", file=sys.stderr)
        except Exception as exc:  # noqa: BLE001
            print(f"  gemini {model}: {type(exc).__name__}: {exc}", file=sys.stderr)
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
    return gemini(prompt, api_key, models)


def summarize_run(ok: int, total: int, changed: int, errors: int, api_key: str,
                  models: list[str], changed_names: list[str]) -> tuple[str | None, str | None]:
    listing = ", ".join(changed_names[:12]) if changed_names else "없음"
    prompt = (
        "아래는 해외 평가인증기관 주간 자동 점검 결과다. 한국어 3줄로 요약하라.\n"
        f"- 점검 대상 {total}개 기관, 정상 응답 {ok}개, 응답 오류 {errors}개\n"
        f"- 본문 변경 감지 {changed}건: {listing}\n"
        "각 줄은 '- '로 시작하고 45자 이내. 사실만 쓰고 추측하지 말 것."
    )
    return gemini(prompt, api_key, models, max_tokens=300)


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
    """기술적 오류 문자열을 화면에 보여 줄 한국어 한 줄로 바꾼다."""
    text = (err or "").lower()
    if status and 400 <= status < 500:
        return {
            401: "접근이 제한되어 있습니다(401)",
            403: "봇 차단으로 접속이 거부되었습니다(403)",
            404: "페이지를 찾을 수 없습니다(404)",
            429: "요청이 제한되었습니다(429)",
        }.get(status, f"서버가 요청을 거부했습니다({status})")
    if status and status >= 500:
        return f"서버 오류가 발생했습니다({status})"
    if "could not resolve" in text or "name or service not known" in text:
        return "도메인 주소를 찾지 못했습니다(사이트 이전·폐쇄 가능)"
    if "timed out" in text or "timeout" in text:
        return "접속 시간이 초과되었습니다(해외 접속 차단 가능)"
    if "http/2" in text or "stream" in text or "reset" in text:
        return "서버가 연결을 끊었습니다(브라우저 외 접속 차단)"
    if "ssl" in text or "certificate" in text:
        return "보안 인증서 문제로 접속하지 못했습니다"
    return "응답을 받지 못했습니다"


def check_one(agency: dict, now_iso: str, prev_row: dict | None) -> dict:
    result = fetch(agency["url"])
    status = result["status"]
    ok = bool(status and status < 400 and len(result["body"]) > 200)
    row = {
        "id": agency["id"],
        "name_ko": agency["name_ko"],
        "name_en": agency["name_en"],
        "acronym": agency["acronym"],
        "country": agency["country"],
        "region": agency["region"],
        "field": agency["field"],
        "role": agency["role"],
        "group": agency["group"],
        "url": agency["url"],
        "note_ko": agency["note_ko"],
        "watch": agency.get("watch", []),
        "checked_at": now_iso,
        "http_status": status,
        "final_url": result["final_url"],
        "method": result["method"],
        "tls_verified": result.get("tls_verified", True),
        "state": "ok" if ok else "error",
        "blocked": bool(status in (401, 403, 429, 503)),
        "empty_page": False,
        "error": None if ok else (result["error"] or f"HTTP {status}"),
        "error_ko": None if ok else humanize_error(status, result["error"]),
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
        # 화면을 자바스크립트로 그리거나 봇 확인 페이지를 돌려준 경우: 이전 정상
        # 스냅샷을 보존하고 오류로 기록한다(비교 기준을 망가뜨리지 않기 위해).
        row["state"] = "error"
        row["blocked"] = challenge
        row["empty_page"] = len(text) < 200
        row["title"] = page["title"] or (prev_row or {}).get("title", "")
        row["error"] = (
            "봇 확인(차단) 페이지가 반환되어 본문을 얻지 못했습니다" if challenge
            else "본문 텍스트를 얻지 못했습니다(자바스크립트 렌더링 의심)"
        )
        row["error_ko"] = row["error"]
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


def main() -> int:
    parser = argparse.ArgumentParser(description="해외 평가인증기관 변경 모니터링")
    parser.add_argument("--only", help="쉼표로 구분한 기관 id 만 점검")
    parser.add_argument("--limit", type=int, help="앞에서부터 N개만 점검")
    parser.add_argument("--workers", type=int, default=6)
    parser.add_argument("--no-summary", action="store_true", help="Gemini 요약 생략")
    args = parser.parse_args()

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
    with ThreadPoolExecutor(max_workers=max(1, args.workers)) as pool:
        rows = list(pool.map(lambda a: check_one(a, now_iso, previous.get(a["id"])), agencies))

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
        digest, digest_model = summarize_run(
            ok, len(rows), len(changed_rows), errors, api_key, models,
            [r["name_ko"] for r in changed_rows],
        )
    else:
        print("  GEMINI_API_KEY 없음 — 요약 없이 해시·변경 감지만 기록")

    # 변경 이력 누적
    CHANGES_PATH.parent.mkdir(parents=True, exist_ok=True)
    if changed_rows:
        with CHANGES_PATH.open("a", encoding="utf-8") as fp:
            for row in changed_rows:
                fp.write(json.dumps({
                    "checked_at": row["checked_at"],
                    "id": row["id"],
                    "name_ko": row["name_ko"],
                    "acronym": row["acronym"],
                    "country": row["country"],
                    "excerpt": row["excerpt"][:600],
                    "summary_ko": row["summary_ko"],
                    "url": row["url"],
                }, ensure_ascii=False) + "\n")

    history: list[dict] = []
    if CHANGES_PATH.exists():
        for line in CHANGES_PATH.read_text(encoding="utf-8").splitlines()[-CHANGE_HISTORY_LIMIT:]:
            try:
                history.append(json.loads(line))
            except Exception:  # noqa: BLE001
                continue
        history.reverse()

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
        },
        "digest_ko": digest,
        "digest_model": digest_model,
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
