#!/usr/bin/env python3
"""기관 공지·뉴스 페이지에서 최근 항목을 뽑아 한국어 요약을 붙이는 모듈.

monitor.py 가 기관별 `news` 설정(URL·모드·선택자)에 따라 호출한다.
- feed   : RSS/Atom 피드의 최근 항목
- items  : 목록 페이지(선택자 → 반복 블록 → 제목 순으로 시도)
- latest : 대표 페이지만 있는 경우(최신 글 1건)
- page   : 제목·요약 위주(변경 감시용)
"""

from __future__ import annotations

import json
import re
from datetime import date, timedelta
from pathlib import Path
from typing import Optional
from urllib.parse import urljoin, urlparse

from bs4 import BeautifulSoup

MAX_ITEMS = 6

MONTHS = {
    "january": 1, "february": 2, "march": 3, "april": 4, "may": 5, "june": 6,
    "july": 7, "august": 8, "september": 9, "october": 10, "november": 11, "december": 12,
}
MONTHS.update({k[:3]: v for k, v in list(MONTHS.items())})
MONTHS.update({"sept": 9})

DIGIT_MAP = str.maketrans("০১২৩৪৫৬৭৮৯๐๑๒๓๔๕๖๗๘๙", "01234567890123456789")

DATE_PATTERNS = (
    (re.compile(r"\b(\d{4})[-./](\d{1,2})[-./](\d{1,2})\b"), "ymd"),
    (re.compile(r"\b(\d{1,2})[-./](\d{1,2})[-./](\d{4})\b"), "dmy"),
    (re.compile(r"\b(\d{1,2})(?:st|nd|rd|th)?\s+([A-Za-z]{3,9})\.?,?\s+(\d{4})\b"), "dMy"),
    (re.compile(r"\b([A-Za-z]{3,9})\.?\s+(\d{1,2}),?\s+(\d{4})\b"), "Mdy"),
    (re.compile(r"(\d{4})\s*년\s*(\d{1,2})\s*월\s*(\d{1,2})\s*일"), "ymd"),
    (re.compile(r"(\d{1,2})\s*월\s*(\d{1,2})\s*일"), "md"),
)

# 연도 없이 월·일만 적는 게시판("07-05", "07.05")용. 제목의 숫자와 섞이지 않도록
# 날짜 형태의 짧은 문자열에서만 읽는다.
SHORT_DATE = re.compile(r"^\s*(\d{1,2})[-./](\d{1,2})\s*$")

LEAD_NOISE = re.compile(
    r"(?i)^(read more( about)?|more|learn more|view|blog|news|notice|notices|press release"
    r"|공지사항|공지|보도자료|새글|기사|article)\s*[:\-–|·]?\s*"
)
# 목록이 분류명을 해시태그로 붙이는 사이트("#secretariat 제목")의 앞머리
LEAD_HASHTAG = re.compile(r"^(#[\w가-힣-]{2,20}\s+){1,3}")
TRAIL_NOISE = re.compile(
    r"(?i)(\s*(read more|continue reading\s*→?|자세히 보기|더보기)\s*$|\s*\[?\s*(pdf|doc|docx|hwp)[^\]]*\]?\s*$|"
    r"\s*\((pdf|doc|docx)[^)]*\)\s*$)"
)
JUNK_TITLE = re.compile(
    r"(?i)^(can.t find|cannot find|contact( us)?|sign ?up|subscribe|newsletter|menu|search|skip to"
    r"|read more|view all|see all|stay informed|related content|quick links|privacy|cookie"
    r"|terms|login|log in|donate|home|about us|follow us|share|download|back to|next|previous"
    r"|검색|로그인|회원가입|더보기|목록|이전|다음|홈|전체보기)\b"
)
# 목록이 제목 뒤에 붙여 주는 첨부 파일 크기·신청 기한 조각("(1.01 MB) 12th Dec 2026 तक …")
FILE_TAIL = re.compile(r"\s*\(\s*\d+(?:\.\d+)?\s*(?:MB|KB|kB|GB)\s*\).*$")
# 첨부 파일 크기("(1.13 MB)", "4.85 MB")는 "1.13"·"4.85"처럼 보여 게시일로 잘못 읽힌다.
# 인도 AYUSH 'What's New' 목록이 실제로 이렇게 날짜 없는 표에 크기만 붙여 두어
# 2026-01-13(1.13 MB)·2026-01-20(1.20 MB)·2026-03-08(3.8 MB) 같은 가짜 게시일이 생겼다.
FILE_SIZE = re.compile(r"\(?\s*\d+(?:[.,]\d+)?\s*(?:MB|KB|kB|GB)\s*\)?", re.I)
# 목록이 함께 보여 주는 '표시 기한'(Display upto: 23rd Nov 2026, "12th Dec 2026 तक उपलब्ध")은
# 게시일이 아니라 전시 종료일이므로 날짜로 읽지 않는다.
DISPLAY_UPTO = (
    re.compile(r"(?i)display\s*up\s*to\s*:?\s*\d{1,2}(?:st|nd|rd|th)?\s*[A-Za-z]{3,9}\.?,?\s*\d{4}"),
    re.compile(r"\d{1,2}(?:st|nd|rd|th)?\s+[A-Za-z]{3,9}\.?,?\s*\d{4}\s*तक\s*उपलब्ध"),
    re.compile(r"(?i)available\s+(?:up\s*)?(?:to|till|until)\s*:?\s*\d{1,2}(?:st|nd|rd|th)?\s*[A-Za-z]{3,9}\.?,?\s*\d{4}"),
)
# 목록이 제목 뒤에 붙여 주는 요일·게시일("Friday, 20 November 2026")
WEEKDAY_TAIL = re.compile(
    r"[,]?\s*(?:Mon|Tues?|Wed(?:nes)?|Thu(?:rs)?|Fri|Sat(?:ur)?|Sun)(?:day)?\s*,?\s*"
    r"\d{1,2}\s+[A-Za-z]{3,9},?\s+\d{4}\s*$", re.I)


def _clean(text: str) -> str:
    text = re.sub(r"\u00a0", " ", text or "")
    text = re.sub(r"[ \t\r\f\v]+", " ", text)
    return text.strip()


def _infer_year(month: int, day: int, today: date | None = None) -> int:
    """월·일만 있을 때 연도를 정한다. 오늘보다 한 달 이상 앞선 날짜는 지난해로 본다."""
    today = today or date.today()
    guess = date(today.year, month, day)
    if guess > today + timedelta(days=31):
        return today.year - 1
    return today.year


def parse_date(text: str, today: date | None = None) -> str | None:
    """여러 표기의 날짜를 YYYY-MM-DD 로 정규화한다(벵골어·태국어 숫자 포함)."""
    if not text:
        return None
    text = text.translate(DIGIT_MAP)
    for pattern, kind in DATE_PATTERNS:
        m = pattern.search(text)
        if not m:
            continue
        g = m.groups()
        try:
            if kind == "ymd":
                y, mo, d = int(g[0]), int(g[1]), int(g[2])
            elif kind == "dmy":
                d, mo, y = int(g[0]), int(g[1]), int(g[2])
            elif kind == "dMy":
                mo = MONTHS.get(g[1][:3].lower()) or MONTHS.get(g[1].lower())
                d, y = int(g[0]), int(g[2])
            elif kind == "md":
                mo, d = int(g[0]), int(g[1])
                y = _infer_year(mo, d, today) if (1 <= mo <= 12 and 1 <= d <= 31) else 0
            else:
                mo = MONTHS.get(g[0][:3].lower()) or MONTHS.get(g[0].lower())
                d, y = int(g[1]), int(g[2])
            if not mo or not (1990 <= y <= 2100) or not (1 <= mo <= 12) or not (1 <= d <= 31):
                continue
            return f"{y:04d}-{mo:02d}-{d:02d}"
        except Exception:  # noqa: BLE001
            continue
    return None


def parse_short_date(text: str, today: date | None = None) -> str | None:
    """'07-05' 처럼 월·일만 적힌 게시 날짜."""
    m = SHORT_DATE.match(text or "")
    if not m:
        return None
    mo, day = int(m.group(1)), int(m.group(2))
    if not (1 <= mo <= 12 and 1 <= day <= 31):
        return None
    return f"{_infer_year(mo, day, today):04d}-{mo:02d}-{day:02d}"


def clean_title(text: str) -> str:
    t = _clean(text)
    for _ in range(3):
        new = LEAD_HASHTAG.sub("", LEAD_NOISE.sub("", t))
        if new == t:
            break
        t = new
    # 목록 UI가 날짜를 제목 앞에 붙여 준 경우("1 November 2026 1 November 2026 …", "2026.8.28 …") 제거
    for _ in range(3):
        stripped = False
        for pattern, _kind in DATE_PATTERNS:
            m = pattern.match(t)
            if m and (m.end() < len(t) - 5):
                t = t[m.end():].strip(" -–|:·»[]()")
                stripped = True
                break
        if not stripped:
            break
    t = TRAIL_NOISE.sub("", t)
    # 꼬리에 붙은 날짜("… Regulation - 2 December 2024") 제거
    for pattern, _kind in DATE_PATTERNS:
        m = re.search(r"[-–—|·(]\s*(" + pattern.pattern + r")\s*\)?$", t)
        if m:
            t = t[: m.start()].strip(" -–|:·(")
            break
    t = re.sub(r"\s+", " ", t).strip(" -–|:·")
    t = FILE_TAIL.sub("", t).strip(" -–|:·")
    t = WEEKDAY_TAIL.sub("", t).strip(" ,-–|:·")
    return t[:200]


def _same_site(href: str, base: str) -> bool:
    host = urlparse(base).netloc.replace("www.", "")
    target = urlparse(href).netloc.replace("www.", "")
    return target == host


def _strip_shell(soup: BeautifulSoup) -> None:
    """스크립트·메뉴 등 화면 틀을 걷어낸다.

    일부 사이트는 본문 전체를 <header> 로 감싸므로, 전체 글자의 1/4 미만인
    머리말·바닥글만 지운다. 게시판 목록 자체를 <nav> 로 감싸는 사이트도 있어
    긴 제목 링크가 여러 개 들어 있는 <nav> 는 본문으로 보고 남긴다.
    """
    total = len(soup.get_text(" "))
    for tag in soup(["script", "style", "noscript", "template", "svg", "iframe", "form", "aside"]):
        tag.decompose()
    for tag in soup.find_all("nav"):
        substantial = [a for a in tag.find_all("a", href=True)
                       if len(_clean(a.get_text(" "))) >= 18]
        if len(substantial) < 4:
            tag.decompose()
    for tag in soup.find_all(["header", "footer"]):
        if total and len(tag.get_text(" ")) < total * 0.25:
            tag.decompose()


def _best_link(node):
    for heading in node.find_all(["h1", "h2", "h3", "h4"]):
        for a in heading.find_all("a", href=True):
            if 12 <= len(_clean(a.get_text(" "))) <= 240:
                return a
    best, best_len = None, 0
    for a in node.find_all("a", href=True):
        t = _clean(a.get_text(" "))
        if 10 <= len(t) <= 240 and len(t) > best_len:
            best, best_len = a, len(t)
    return best


def _normalize_items(items, base, exclude, min_title=12):
    """제목·링크·날짜를 정리하고 중복을 제거한다."""
    out, seen_url, seen_title = [], set(), set()
    for it in items:
        title = clean_title(it.get("title", ""))
        url = it.get("url") or ""
        if not title or len(title) < min_title:
            continue
        if JUNK_TITLE.match(title):
            continue
        if exclude and re.search(exclude, title, re.I):
            continue
        if url and not url.startswith("http"):
            url = urljoin(base, url)
        key_url = url.split("#")[0].rstrip("/")
        key_title = re.sub(r"\W+", "", title.lower())[:60]
        if key_url and key_url in seen_url:
            continue
        if key_title in seen_title:
            continue
        if key_url:
            seen_url.add(key_url)
        seen_title.add(key_title)
        out.append({
            "title": title,
            "url": url,
            "date": it.get("date") or parse_date(FILE_SIZE.sub(" ", title)),
            "snippet": _clean(it.get("snippet", ""))[:400],
        })
    # 신청 기한·행사 예정일을 게시일로 잘못 읽은 경우가 있어, 훨씬 앞선 날짜는 버린다.
    limit = (date.today() + timedelta(days=1)).isoformat()
    for item in out:
        if item.get("date") and item["date"] > limit:
            item["date"] = None
    dated = [i for i in out if i["date"]]
    if dated and len(dated) >= max(2, len(out) // 2):
        out.sort(key=lambda i: i["date"] or "0000", reverse=True)
    return out


def feed_items(body: bytes, base: str, exclude: str | None = None) -> list[dict]:
    try:
        soup = BeautifulSoup(body, "xml")
    except Exception:  # noqa: BLE001 - XML 파서가 없는 환경에서는 기본 파서로 읽는다
        soup = BeautifulSoup(body, "html.parser")
    entries = soup.find_all("item") or soup.find_all("entry")
    items = []
    for entry in entries:
        title_el = entry.find("title")
        title = title_el.get_text(" ", strip=True) if title_el else ""
        link_el = entry.find("link")
        href = ""
        if link_el is not None:
            href = link_el.get("href") or link_el.get_text(strip=True) or ""
        if not href:
            guid = entry.find("guid")
            href = guid.get_text(strip=True) if guid else ""
        date_el = entry.find("pubDate") or entry.find("published") or entry.find("updated") or entry.find("date")
        date = parse_date(date_el.get_text(" ", strip=True)) if date_el else None
        desc_el = entry.find("description") or entry.find("summary") or entry.find("content")
        snippet = ""
        if desc_el is not None:
            snippet = _clean(BeautifulSoup(desc_el.get_text(" "), "html.parser").get_text(" "))[:400]
        items.append({"title": title, "url": href, "date": date, "snippet": snippet})
    return _normalize_items(items, base, exclude)


def _context_date(ctx: str, today: date | None = None) -> str | None:
    """목록 한 줄의 글자에서 게시 날짜를 찾는다(월·일만 적은 게시판 포함).

    파일 크기("(1.13 MB)")와 '표시 기한'(Display upto: …)은 날짜가 아니므로 먼저 걷어낸다.
    """
    ctx = FILE_SIZE.sub(" ", ctx or "")
    for pattern in DISPLAY_UPTO:
        ctx = pattern.sub(" ", ctx)
    found = parse_date(ctx, today)
    if found:
        return found
    for token in reversed(re.findall(r"(?<!\d)\d{1,2}[-./]\d{1,2}(?!\d)", ctx)):
        found = parse_short_date(token, today)
        if found:
            return found
    return None


def selector_items(body: bytes, base: str, selector: str, exclude: str | None = None) -> list[dict]:
    soup = BeautifulSoup(body, "html.parser")
    _strip_shell(soup)
    items = []
    for el in soup.select(selector)[: MAX_ITEMS * 3]:
        a = _best_link(el)
        if a is None:
            heading = el.find(["h1", "h2", "h3", "h4"])
            if heading is None:
                if len(_clean(el.get_text(" "))) < 12:
                    continue
                title = el.get_text(" ")
                href = ""
            else:
                title = heading.get_text(" ")
                link = heading.find("a", href=True)
                href = urljoin(base, link["href"]) if link else ""
        else:
            title = a.get_text(" ")
            href = urljoin(base, a["href"])
        ctx = _clean(el.get_text(" "))
        items.append({"title": title, "url": href, "date": _context_date(ctx), "snippet": ctx[:300]})
    return _normalize_items(items, base, exclude)


def grouped_items(body: bytes, base: str, exclude: str | None = None) -> list[dict]:
    """같은 모양으로 반복되는 목록 블록을 찾아 항목으로 읽는다."""
    soup = BeautifulSoup(body, "html.parser")
    _strip_shell(soup)
    best: list[dict] = []
    best_score = 0.0
    for parent in soup.find_all(["ul", "ol", "div", "section", "nav", "table", "tbody", "dl"]):
        kids = parent.find_all(recursive=False)
        # 게시판마다 <li>·<div> 뿐 아니라 <a> 를 바로 나열하기도 한다.
        if kids and all(kid.name == "a" and kid.get("href") for kid in kids):
            members_iter = [kids]
        else:
            buckets: dict[tuple, list] = {}
            for kid in kids:
                sig = (kid.name, tuple(sorted(kid.get("class") or [])))
                buckets.setdefault(sig, []).append(kid)
            members_iter = [m for m in buckets.values() if len(m) >= 3]
        if not any(3 <= len(m) <= 60 for m in members_iter):
            continue
        for members in members_iter:
            if not (3 <= len(members) <= 60):
                continue
            items = []
            for member in members:
                if member.name == "a":
                    a = member
                else:
                    a = _best_link(member)
                if a is None:
                    items = []
                    break
                raw = (a.get("href") or "").strip()
                if raw in ("", "#") or raw.lower().startswith("javascript"):
                    href = ""
                else:
                    href = urljoin(base, raw)
                    if not href.startswith("http") or not _same_site(href, base):
                        items = []
                        break
                ctx = _clean(member.get_text(" "))
                items.append({
                    "title": a.get_text(" "), "url": href,
                    "date": _context_date(ctx), "snippet": ctx[:300],
                })
            if len(items) < 3:
                continue
            dated = sum(1 for i in items if i["date"])
            avg = sum(len(_clean(i["title"])) for i in items) / len(items)
            score = len(items) + dated * 2.0
            if 20 <= avg <= 150:
                score += 2
            if score > best_score and 20 <= avg <= 200:
                best_score, best = score, items
    return _normalize_items(best, base, exclude) if best_score >= 6 else []


def heading_items(body: bytes, base: str, exclude: str | None = None) -> list[dict]:
    soup = BeautifulSoup(body, "html.parser")
    _strip_shell(soup)
    items = []
    for heading in soup.find_all(["h1", "h2", "h3"]):
        title = _clean(heading.get_text(" "))
        if not (12 <= len(title) <= 200):
            continue
        link = heading.find("a", href=True) or heading.find_parent("a", href=True)
        href = urljoin(base, link["href"]) if link else ""
        ctx = _clean(heading.parent.get_text(" "))[:300] if heading.parent else ""
        items.append({"title": title, "url": href, "date": _context_date(ctx) or parse_date(title),
                      "snippet": ctx})
    return _normalize_items(items, base, exclude)


def latest_item(body: bytes, base: str, page_title: str, exclude: str | None = None) -> list[dict]:
    """목록이 없는 대표 페이지: 대표 제목 + 첫 문단 1건."""
    soup = BeautifulSoup(body, "html.parser")
    og = soup.find("meta", attrs={"property": "og:title"})
    candidates = []
    for heading in soup.find_all(["h1", "h2", "h3", "h4", "h5", "h6"]):
        text = _clean(heading.get_text(" "))
        if not (12 <= len(text) <= 200):
            continue
        if heading.name in ("h4", "h5", "h6") and len(text) < 24:
            continue
        candidates.append(text)
    fallback = (og.get("content") if og else "") or (soup.title.get_text(" ") if soup.title else page_title)
    fallback = re.split(r"\s+[|•·–—]\s+", _clean(fallback))[0]
    title = ""
    for candidate in candidates:
        if JUNK_TITLE.match(candidate):
            continue
        title = candidate
        break
    title = title or fallback or page_title
    _strip_shell(soup)
    main = soup.find("main") or soup.find("article") or soup.body or soup
    paragraphs, chars = [], 0
    for p in main.find_all(["p", "li"]):
        text = _clean(p.get_text(" "))
        if len(text) < 40:
            continue
        paragraphs.append(text)
        chars += len(text)
        if chars > 400:
            break
    body_text = _clean(main.get_text(" "))
    return _normalize_items([{
        "title": title,
        "url": base,
        "date": parse_date(body_text[:400]),
        "snippet": " ".join(paragraphs)[:400],
    }], base, exclude, min_title=4)


def page_signature(body: bytes) -> str:
    """페이지가 실제로 보여 주는 제목·소제목 묶음(변경 판정용)."""
    soup = BeautifulSoup(body, "html.parser")
    _strip_shell(soup)
    parts = [_clean(soup.title.get_text(" ")) if soup.title else ""]
    for tag in soup.find_all(["h1", "h2", "h3"]):
        text = _clean(tag.get_text(" "))
        if 2 < len(text) <= 200:
            parts.append(text)
    return "\n".join(parts[:80])


def extract(body: bytes, base: str, cfg: dict, page_title: str = "") -> tuple[list[dict], str]:
    """설정에 따라 항목을 뽑는다. (items, 사용한 방법)"""
    mode = (cfg.get("mode") or "auto").lower()
    exclude = cfg.get("exclude")
    selector = cfg.get("selector")
    head = body[:2000].lstrip()
    looks_feed = head.startswith(b"<?xml") or b"<rss" in head or b"<feed" in head

    if mode in ("feed", "auto") and looks_feed:
        items = feed_items(body, base, exclude)
        if items:
            return _finalize(items, cfg), "feed"
        if mode == "feed":
            return [], "feed"

    if mode in ("items", "auto") and selector:
        items = selector_items(body, base, selector, exclude)
        if items:
            return _finalize(items, cfg), "selector"
        if mode == "items":
            return [], "selector"

    if mode in ("items", "auto"):
        items = grouped_items(body, base, exclude)
        if items:
            return _finalize(items, cfg), "list"

    if mode in ("items", "auto", "page"):
        items = heading_items(body, base, exclude)
        if items:
            return _finalize(items, cfg), "headings"

    if mode in ("latest", "auto", "page"):
        items = latest_item(body, base, page_title, exclude)
        if items:
            return _finalize(items, cfg), "latest"
    return [], "none"


def _finalize(items: list[dict], cfg: dict) -> list[dict]:
    """게시판 정렬을 맞춘다. 오래된 글이 위에 오는 목록(order=asc)은 뒤에서 고른다."""
    if (cfg.get("order") or "").lower() == "asc":
        return list(reversed(items[-MAX_ITEMS:]))
    return items[:MAX_ITEMS]


# --------------------------------------------------------------------------- #
# 요약
# --------------------------------------------------------------------------- #
def _strip_leading_noise(text: str) -> str:
    text = _clean(text)
    for _ in range(3):
        before = text
        text = LEAD_NOISE.sub("", text)
        for pattern, _kind in DATE_PATTERNS:
            m = pattern.match(text)
            if m:
                text = text[m.end():].strip(" -–|:·»[]()")
        text = TRAIL_NOISE.sub("", text)
        if text == before:
            break
    return _clean(text)


def fallback_summary(item: dict) -> str:
    """AI 요약이 없을 때: 원문 첫 문장을 짧게 정리한다."""
    text = _strip_leading_noise(item.get("snippet") or "")
    text = re.sub(r"\s+", " ", text).strip()
    # 목록이 함께 보여 주는 작성자·게시일 꼬리("관리자 07-05")를 떼어 낸다.
    text = re.sub(r"\s*(관리자|admin|administrator|staff)\s+\d{1,2}[-./]\d{1,2}\s*$", "", text, flags=re.I)
    if text:
        sentence = re.split(r"(?<=[.!?。])\s", text)[0]
        if len(sentence) > 160:
            sentence = sentence[:157].rstrip() + "…"
        return sentence.strip()
    return ""


def apply_curated(items: list[dict], curated: dict | None) -> None:
    """사람이 검토해 둔 한국어 요약을 항목에 붙인다."""
    if not curated:
        return
    rules = curated.get("items") or []
    for item in items:
        if item.get("summary_src") in ("curated", "manual"):
            continue
        haystack = f"{item.get('title','')} {item.get('url','')}".lower()
        flat = re.sub(r"[^a-z0-9가-힣]+", "", haystack)
        for rule in rules:
            key = (rule.get("match") or "").lower()
            key_flat = re.sub(r"[^a-z0-9가-힣]+", "", key)
            if key and key in haystack or (key_flat and key_flat in flat):
                item["summary_ko"] = rule.get("summary")
                item["summary_src"] = "curated"
                if rule.get("title_ko"):
                    item["title_ko"] = rule["title_ko"]
                break


def merge_cache(old_items: list[dict], new_items: list[dict]) -> list[dict]:
    """직전 점검에서 만든 요약을 새 목록에 다시 붙인다."""
    cache: dict[str, dict] = {}
    for item in old_items or []:
        for key in _item_keys(item):
            cache[key] = item
    for item in new_items:
        if item.get("summary_ko"):
            continue
        for key in _item_keys(item):
            hit = cache.get(key)
            if hit and hit.get("summary_ko"):
                item["summary_ko"] = hit["summary_ko"]
                item["summary_src"] = hit.get("summary_src", "cached")
                break
    return new_items


def _item_keys(item: dict) -> list[str]:
    keys = []
    url = (item.get("url") or "").split("#")[0].rstrip("/")
    if url:
        keys.append(url)
    title = re.sub(r"\W+", "", (item.get("title") or "").lower())[:60]
    if title:
        keys.append(title)
    return keys


def new_items(old_items: list[dict], new_items: list[dict]) -> list[dict]:
    seen = set()
    for item in old_items or []:
        seen.update(_item_keys(item))
    fresh = []
    for item in new_items or []:
        if any(key in seen for key in _item_keys(item)):
            continue
        fresh.append(item)
    return fresh


def keywords_for(items: list[dict], curated: dict | None, watch: list[str], limit: int = 5) -> list[str]:
    tags: list[str] = []
    if curated and curated.get("keywords"):
        # 검토된 태그가 있으면 그대로 쓴다(자동 추출은 잡음이 많다).
        return list(curated["keywords"])[:limit]
    for item in items:
        for m in re.findall(r"\b[A-Z][A-Za-z&.-]{2,}\b", item.get("title", "")):
            if m.lower() in ("the", "and", "for", "with", "new", "news", "read", "more"):
                continue
            if m not in tags:
                tags.append(m)
    for w in watch:
        if w not in tags:
            tags.append(w)
    return tags[:limit]


def load_curated(path: Path) -> dict:
    if not path.exists():
        return {}
    try:
        return json.loads(path.read_text(encoding="utf-8")).get("agencies", {})
    except Exception:  # noqa: BLE001
        return {}


def load_manual(path: Path) -> list[dict]:
    if not path.exists():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return []
    entries = data.get("entries") if isinstance(data, dict) else data
    out = []
    for entry in entries or []:
        if not isinstance(entry, dict) or not entry.get("summary_ko"):
            continue
        out.append({
            "date": entry.get("date") or "",
            "title": entry.get("title") or "",
            "url": entry.get("url") or "",
            "summary_ko": entry["summary_ko"],
            "source": entry.get("source") or "담당자 확인",
            "added_at": entry.get("added_at") or "",
        })
    out.sort(key=lambda e: (e.get("date") or "", e.get("added_at") or ""), reverse=True)
    return out


# --------------------------------------------------------------------------- #
# 한국어 제목 병기 (비영어권 공지)
# --------------------------------------------------------------------------- #
# 데바나가리(힌디어)·벵골어·태국어·아랍어·가나·한자. 한글은 '한국어 제목'이므로 넣지 않는다.
FOREIGN_SCRIPT = re.compile(
    "[\u0900-\u097f\u0980-\u09ff\u0e00-\u0e7f\u0600-\u06ff\u3040-\u30ff\u4e00-\u9fff]"
)
SUMMARY_TAIL = re.compile(r"(?:입니다|습니다|합니다|됩니다|드립니다|했습니다|였습니다)\s*[.。]?\s*$")


def needs_title_ko(title: str | None) -> bool:
    """제목이 라틴 문자·한글이 아닌 문자(힌디어·벵골어·일본어·중국어 등)를 쓰는지."""
    return bool(FOREIGN_SCRIPT.search(title or ""))


def title_from_summary(summary: str | None) -> str:
    """검토된 한국어 요약에서 짧은 제목을 만든다(사람이 쓴 title_ko 가 없을 때의 대체)."""
    text = re.sub(r"\s+", " ", (summary or "")).strip()
    if not text:
        return ""
    text = re.split(r"(?<=[.!?。])\s", text)[0]
    text = SUMMARY_TAIL.sub("", text).strip(" .·-")
    return text[:90]


def ensure_title_ko(item: dict) -> None:
    """비영어권 제목에 한국어 짧은 제목(title_ko)을 붙인다.

    우선순위: 검토된 규칙(curated 의 title_ko) > 한국어 요약에서 만든 제목.
    사람이 쓴 요약이 없으면 제목을 지어내지 않고 비워 둔다(원문 제목만 표시).
    """
    if item.get("title_ko") or not needs_title_ko(item.get("title")):
        return
    made = title_from_summary(item.get("summary_ko"))
    if made:
        item["title_ko"] = made
        item["title_ko_src"] = item.get("summary_src") or "auto"
