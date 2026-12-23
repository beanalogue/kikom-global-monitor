#!/usr/bin/env python3
"""이번 주 한평원 종합 브리핑 자동 생성.

근거는 `docs/data/status.json`(기관별 최신 동향·새 소식·본문 변경)과
`docs/data/modu_indirect.json`(접속 제한 기관 간접 확인, 검증 항목) 뿐이다.

생성 엔진: Upstage Solar Pro 4 우선 → 실패/키 없음 시 Gemma 4 무료 경로 폴백
           → 둘 다 안 되면 규칙 기반(원문 요약 그대로 묶기).
결과는 `docs/data/weekly_brief.json` 과 `data/weekly_brief.json` 에 같이 저장하고,
어느 엔진이 만들었는지(`engine`, `engine_detail`)를 남겨 대시보드 배지에 표시한다.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import ai_provider  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
STATUS_PATH = ROOT / "docs" / "data" / "status.json"
MODU_PATH = ROOT / "docs" / "data" / "modu_indirect.json"
OUT_PATH = ROOT / "docs" / "data" / "weekly_brief.json"
MIRROR_PATH = ROOT / "data" / "weekly_brief.json"

KST = timezone(timedelta(hours=9))
AUDIENCE = "한평원(IKMEE) 학술홍보위원회·국제협력"
TITLE = "이번 주 한평원 종합 브리핑"

# 목록 페이지의 안내 문구·메뉴가 제목으로 잡힌 항목은 브리핑 재료에서 뺀다.
JUNK_TITLE = re.compile(
    r"(?i)^(one moment, please\.?|do you need to do one of the following"
    r"|raise a concern about a practitioner|log on to the practitioner portal"
    r"|links to the national boards websites|skip to|cookie|privacy|copyright"
    r"|read more|view all|search|login|log in|home)$"
)
HANGUL = re.compile(r"[가-힣]")
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")

FALLBACK_TAG_RULES = (
    ("국제 인정", ("recognition", "인정", "wfme", "who", "국제")),
    ("고등교육 질보증", ("chea", "enqa", "qaa", "inqaahe", "고등교육", "benchmark", "accredit")),
    ("중의학·침술 규제·기준", ("tcmpb", "cmba", "bacc", "tcmab", "baab", "acupunct", "중의학", "침술", "cpe", "등록", "규제")),
    ("인증기준·편람", ("kas2022", "기준", "편람", "standards", "manual")),
)

# 대시보드 배지·칼럼에 쓰는 짧은 주제 태그. 모델이 합친 태그를 내면 이 중 하나로 정리한다.
BRIEF_TAGS = (
    "국제 인정", "고등교육 질보증", "중의학·침술 규제·기준",
    "인증기준·편람", "면허·규제", "학술·국제회의", "일반·기타",
)


def _normalize_tag(raw_tag: str, text: str) -> str:
    tag = _clean(raw_tag)
    low = (text or "").lower()
    keywords = {
        "국제 인정": ("인정", "recognition", "wfme"),
        "고등교육 질보증": ("고등교육", "질보증", "chea", "enqa", "qaa", "inqaahe", "accredit", "benchmark", "교육부"),
        "중의학·침술 규제·기준": ("중의학", "침술", "tcmpb", "cmba", "bacc", "tcmab", "baab", "등록", "cpe", "규제", "면허", "acupunct"),
        "인증기준·편람": ("인증기준", "편람", "kas2022", "기준서", "standards"),
        "면허·규제": ("면허", "규제", "등록", "licens", "tga", "과태료", "infringement"),
        "학술·국제회의": ("학술", "회의", "conference", "congress", "forum", "심포지엄"),
    }
    for known in BRIEF_TAGS:
        if known in tag:
            needles = keywords.get(known, ())
            if not needles or any(n in low for n in needles):
                return known
    return _guess_tag(text or tag)


def _clean(text) -> str:
    return " ".join(str(text or "").replace("\u00a0", " ").split())


def _has_hangul(text: str) -> bool:
    return bool(HANGUL.search(text or ""))


def _valid_date(value) -> str:
    value = str(value or "").strip()[:10]
    if DATE_RE.match(value):
        try:
            datetime.strptime(value, "%Y-%m-%d")
            return value
        except Exception:  # noqa: BLE001
            return ""
    return ""


def _parse_day(value):
    value = _valid_date(value)
    if not value:
        return None
    return datetime.strptime(value, "%Y-%m-%d").date()


def _looks_junk(title: str) -> bool:
    return bool(JUNK_TITLE.match(_clean(title)))


def _guess_tag(text: str) -> str:
    low = (text or "").lower()
    best, best_hits = "일반·기타", 0
    for tag, needles in FALLBACK_TAG_RULES:
        hits = sum(1 for n in needles if n in low)
        if hits > best_hits:
            best, best_hits = tag, hits
    return best


# --------------------------------------------------------------------------- #
# 근거 소스 수집
# --------------------------------------------------------------------------- #
def collect_sources(status: dict, modu: dict | None, today, window_days: int = 60) -> list[dict]:
    """status.json·modu_indirect.json 에서 브리핑 후보 소스를 모아 S1… id 를 붙인다."""
    cutoff = today - timedelta(days=window_days)
    sources: list[dict] = []
    index: dict[str, dict] = {}

    def add(*, agency="", acronym="", name_ko="", date="", title="", title_ko="",
            summary="", url="", kind="") -> dict | None:
        title = _clean(title)
        title_ko = _clean(title_ko)
        summary = _clean(summary)
        if not (title or summary):
            return None
        if _looks_junk(title):
            return None
        url = str(url or "").strip()
        key = url.split("#")[0].rstrip("/") if url else f"{acronym}|{title}"
        if key in index:
            return index[key]
        src = {
            "agency": agency or "",
            "acronym": acronym or "",
            "name_ko": name_ko or "",
            "date": _valid_date(date),
            "title": title[:240],
            "title_ko": title_ko[:200],
            "summary": summary[:600],
            "url": url,
            "kind": kind,
        }
        index[key] = src
        sources.append(src)
        return src

    status_date = _valid_date(str(status.get("generated_at") or "")[:10])

    # 1) 본문 변경 감지 — 한평원 자체 점검만 소스로 넣는다.
    #    (다른 기관의 '홈페이지 본문 변경'은 같은 소식이 news 항목으로 이미 들어와 있어
    #    참고 링크가 기관 홈페이지로만 가는 중복 소스가 된다.)
    for change in status.get("changed_pages") or []:
        if change.get("id") != "ikmee":
            continue
        add(
            agency=change.get("id") or "",
            acronym=change.get("acronym") or "",
            name_ko=change.get("name_ko") or "",
            date=status_date,
            title=f"{change.get('name_ko') or change.get('acronym') or ''} 홈페이지 본문 변경",
            summary=change.get("summary_ko") or "",
            url=change.get("url") or "",
            kind="page_change",
        )

    # 2) 이번 점검의 새 소식
    for item in status.get("new_items") or []:
        add(
            agency=item.get("id") or "",
            acronym=item.get("acronym") or "",
            name_ko=item.get("name_ko") or "",
            date=item.get("date") or "",
            title=item.get("title") or "",
            title_ko=item.get("title_ko") or "",
            summary=item.get("summary_ko") or item.get("title") or "",
            url=item.get("url") or "",
            kind="new",
        )

    # 3) 접속 제한 기관의 간접 확인(원문 검증 통과분만)
    for item in (modu or {}).get("items") or []:
        if item.get("verified") is False:
            continue
        if item.get("date") and _parse_day(item.get("date")) and _parse_day(item.get("date")) < cutoff:
            continue
        add(
            agency=item.get("agency") or "",
            acronym=item.get("acronym") or "",
            name_ko=item.get("agency_name_ko") or "",
            date=item.get("date") or "",
            title=item.get("title") or "",
            title_ko=item.get("title_ko") or "",
            summary=item.get("summary") or item.get("summary_ko") or item.get("title_ko") or "",
            url=item.get("source_url") or item.get("url") or "",
            kind="indirect",
        )

    # 4) 기관별 최근 항목(60일 창, 날짜가 확인된 항목만)
    for agency in status.get("agencies") or []:
        for item in (agency.get("updates") or {}).get("items") or []:
            day = _parse_day(item.get("date"))
            if day is None or day < cutoff:
                continue
            add(
                agency=agency.get("id") or "",
                acronym=agency.get("acronym") or "",
                name_ko=agency.get("name_ko") or "",
                date=item.get("date") or "",
                title=item.get("title") or "",
                title_ko=item.get("title_ko") or "",
                summary=item.get("summary_ko") or item.get("title") or "",
                url=item.get("url") or "",
                kind="news",
            )
        for manual in agency.get("manual") or []:
            add(
                agency=agency.get("id") or "",
                acronym=agency.get("acronym") or "",
                name_ko=agency.get("name_ko") or "",
                date=manual.get("date") or "",
                title=manual.get("title") or "담당자 확인",
                summary=manual.get("summary_ko") or "",
                url=manual.get("url") or agency.get("url") or "",
                kind="manual",
            )

    for idx, src in enumerate(sources, 1):
        src["id"] = f"S{idx}"
    return sources


def build_indirect_note(modu: dict | None) -> str:
    """접속 제한 기관 간접 확인 현황을 수치로 정확하게 정리한다(모델에 맡기지 않는다)."""
    if not isinstance(modu, dict):
        return ""
    targets = modu.get("target_agencies") or []
    if not targets:
        return ""
    total = len(targets)
    indirect = [t for t in targets if t.get("outcome") == "indirect"]
    no_news = [t for t in targets if t.get("outcome") == "no_news"]
    covered = [t for t in targets if t.get("outcome") == "covered_in_status"]
    items = len(modu.get("items") or [])
    parts = []
    if indirect:
        parts.append(
            f"접속 제한 기관 {total}곳 중 {len(indirect)}곳"
            f"({'·'.join(str(t.get('acronym') or '') for t in indirect)})에서 "
            f"간접 확인 소식 {items}건을 확인했습니다."
        )
    else:
        parts.append(f"접속 제한 기관 {total}곳에서 간접 확인 소식이 확인되지 않았습니다.")
    if no_news:
        parts.append(
            f"{len(no_news)}곳({'·'.join(str(t.get('acronym') or '') for t in no_news)})은 확인된 신규 소식이 없습니다."
        )
    else:
        parts.append("확인된 신규 소식은 없습니다.")
    if covered:
        parts.append(
            f"{'·'.join(str(t.get('acronym') or '') for t in covered)}는 기존 주간 점검 피드에 소식이 수록되어 있습니다."
        )
    return " ".join(parts)


def build_ikmee_note(status: dict, sources: list[dict]) -> str:
    """한평원(IKMEE) 관련 소스가 있을 때만 쓰는 기본 문장."""
    for change in status.get("changed_pages") or []:
        if change.get("id") == "ikmee" and change.get("summary_ko"):
            day = _valid_date(str(status.get("generated_at") or "")[:10])
            label = f"{int(day[5:7])}/{int(day[8:10])}" if day else ""
            stamp = f"({label})" if label else ""
            return f"한평원 자체 점검{stamp}: {_clean(change['summary_ko'])}"
    for src in sources:
        if (src.get("acronym") or "").upper() == "IKMEE" and src.get("summary"):
            return f"한평원 관련: {_clean(src['summary'])[:200]}"
    return ""


# --------------------------------------------------------------------------- #
# 프롬프트
# --------------------------------------------------------------------------- #
def build_prompt(status: dict, sources: list[dict], *, date: str, week_from: str) -> str:
    summary = status.get("summary") or {}
    total = summary.get("total") or len(status.get("agencies") or [])
    ok = summary.get("ok") or 0
    errors = summary.get("error") or 0
    changed = summary.get("changed") or len(status.get("changed_pages") or [])
    new_items = summary.get("new_items") or len(status.get("new_items") or [])
    lines = []
    for src in sources:
        kind = src.get("kind") or "news"
        when = src.get("date") or "날짜 미상"
        title = src.get("title_ko") or src.get("title") or ""
        if src.get("title_ko") and src.get("title") and src["title_ko"] != src["title"]:
            title = f"{src['title_ko']} / {src['title']}"
        label = " ".join(x for x in (src.get("acronym") or "", src.get("name_ko") or "") if x)
        lines.append(f"[{src['id']}] ({kind}, {when}) {label} — {title} | 요약: {src.get('summary') or ''}")

    return (
        "아래 [검증 소스]만 근거로 '이번 주 한평원 종합 브리핑'을 한국어로 작성하라.\n"
        "독자는 한평원(IKMEE) 학술홍보위원회·국제협력 담당자다. 평가인증 기준·면허·등록 규제·국제 인정의 변화를 우선한다.\n\n"
        "[점검 개요]\n"
        f"- 기준일: {date} (최근 {week_from} ~ {date})\n"
        f"- 점검 대상 {total}개 기관: 정상 응답 {ok}개, 응답 오류 {errors}개\n"
        f"- 이번 점검 본문 변경 {changed}건, 새 소식 {new_items}건, 후보 소스 {len(sources)}건\n\n"
        "[검증 소스] (형식: [ID] (유형, 날짜) 기관 — 제목 | 요약)\n"
        + "\n".join(lines)
        + "\n\n"
        "작성 규칙:\n"
        "1. points 는 서로 다른 주제로 3개(꼭 필요하면 4개). 각 point 는 한 가지 주제·흐름에 집중한다.\n"
        "2. [검증 소스]에 적힌 사실만 쓴다. 소스에 없는 날짜·인물·기관·수치·전망을 만들지 않는다.\n"
        "3. body 는 사실 중심의 한국어 2~4문장(360자 이내). 날짜·기관명·문서명은 소스와 정확히 일치시킨다.\n"
        "4. 각 point 에는 핵심 소스 2~4개만 인용한다(source_ids 최대 4개). [검증 소스]에 있는 ID만 쓰고, body 는 그 소스들에 관해서만 쓴다.\n"
        "5. date 는 그 point 가 참조한 소스에 있는 대표 날짜(가장 최근)를 YYYY-MM-DD 로 쓴다.\n"
        "6. tag 는 짧은 주제어(예: 국제 인정, 중의학·침술 규제·기준, 고등교육 질보증, 인증기준·편람, 학술·국제회의).\n"
        "7. 유형이 indirect 인 소스를 쓰면 공식 사이트에서 직접 확인하지 못한 '간접 확인' 내용임을 body 에 반드시 밝힌다.\n"
        "8. headline 은 이번 주 전체 흐름을 한 줄로 압축한 한국어 제목(90자 이내).\n"
        "9. ikmee_note 는 한평원(IKMEE) 관련 소스가 있을 때만 한 문장으로 쓰고, 없으면 빈 문자열로 둔다.\n"
        "10. 우선순위: 이번 점검의 new 소스와 최근 14일 이내 소식 → 인증·인정 결정 → 면허·등록·규제 기준 변경 → 평가기준·편람 개정 → 국제기구·학회의 정책 결정. "
        "행사 안내·전시·채용·인사·단순 참석 소식은 다른 주제가 없을 때만 쓰고, 접속 제한 기관의 간접 확인 소스라도 중요한 규제·기준 소식이면 포함한다.\n"
        "11. 과장·수식어·전망은 쓰지 않는다. 담백한 보고 문체.\n\n"
        "출력은 아래 형식의 JSON 객체 하나만 출력한다. 설명·코드 펜스·머리말 금지.\n"
        '{"headline": "...", "points": [{"rank": 1, "tag": "...", "title": "...", '
        '"body": "...", "date": "YYYY-MM-DD", "source_ids": ["S1", "S2"]}], "ikmee_note": "..."}'
    )


# --------------------------------------------------------------------------- #
# 응답 검증·정규화
# --------------------------------------------------------------------------- #
def _ref_from_source(src: dict) -> dict:
    label = src.get("title") or src.get("title_ko") or ""
    return {
        "agency": src.get("agency") or "",
        "acronym": src.get("acronym") or "",
        "name": f"{src.get('acronym') or src.get('name_ko') or ''} — {label}".strip(" —"),
        "date": src.get("date") or "",
        "url": src.get("url") or "",
    }


def normalize_brief(raw: dict | None, sources: list[dict], *, date: str, week_from: str) -> dict | None:
    """모델이 만든 JSON 을 검증한다: 실제 소스 ID·URL 이 있는 point 만 남기고, 날짜·순위를 정리한다."""
    if not isinstance(raw, dict):
        return None
    by_id = {s["id"]: s for s in sources}
    points_in = raw.get("points")
    if not isinstance(points_in, list):
        return None
    points: list[dict] = []
    for candidate in points_in:
        if not isinstance(candidate, dict):
            continue
        title = _clean(candidate.get("title"))[:140]
        body = _clean(candidate.get("body"))[:450]
        if not title or not body or not _has_hangul(title) or not _has_hangul(body):
            continue
        source_ids = []
        raw_ids = candidate.get("source_ids") or candidate.get("sources") or []
        if isinstance(raw_ids, str):
            raw_ids = [raw_ids]
        for sid in raw_ids:
            sid = str(sid).strip().strip("[]")
            if sid in by_id and sid not in source_ids:
                source_ids.append(sid)
        source_ids = source_ids[:4]
        if not source_ids:
            continue
        refs, seen_urls = [], set()
        for sid in source_ids:
            src = by_id[sid]
            url = src.get("url") or ""
            if not url or url in seen_urls:
                continue
            seen_urls.add(url)
            refs.append(_ref_from_source(src))
        if not refs:
            continue
        if any(by_id[sid].get("kind") == "indirect" for sid in source_ids) and "간접" not in body:
            body = (body[:420] + " (공식 사이트 접속 제한으로 일부는 간접 확인한 내용입니다.)").strip()
        point_date = _valid_date(candidate.get("date"))
        if not point_date:
            dates = [by_id[sid].get("date") for sid in source_ids if _valid_date(by_id[sid].get("date"))]
            point_date = max(dates, default="")
        tag = _normalize_tag(candidate.get("tag"), f"{title} {body}")
        points.append({
            "rank": len(points) + 1,
            "tag": tag,
            "title": title,
            "body": body,
            "date": point_date,
            "refs": refs,
        })
        if len(points) >= 5:
            break
    if not points:
        return None
    headline = _clean(raw.get("headline"))[:120]
    if not headline or not _has_hangul(headline):
        acronyms = []
        for p in points:
            for ref in p["refs"]:
                acr = ref.get("acronym")
                if acr and acr not in acronyms:
                    acronyms.append(acr)
        headline = "이번 주 주요 동향 — " + "·".join(acronyms[:5])
    ikmee_note = _clean(raw.get("ikmee_note"))[:300]
    if ikmee_note and not (_has_hangul(ikmee_note) and ("한평원" in ikmee_note or "IKMEE" in ikmee_note or "한의학교육평가원" in ikmee_note)):
        ikmee_note = ""
    return {
        "headline": headline,
        "points": points,
        "ikmee_note": ikmee_note,
        "references": _flatten_references(points),
    }


def _flatten_references(points: list[dict]) -> list[dict]:
    refs, seen = [], set()
    for point in points:
        for ref in point.get("refs") or []:
            url = ref.get("url") or ""
            if url and url in seen:
                continue
            seen.add(url)
            refs.append(ref)
    return refs


# --------------------------------------------------------------------------- #
# 규칙 기반 폴백
# --------------------------------------------------------------------------- #
def _rule_score(src: dict) -> tuple:
    kind_weight = {"new": 30, "indirect": 20, "news": 10, "manual": 15}.get(src.get("kind") or "", 0)
    day = _parse_day(src.get("date"))
    recency = day.toordinal() if day else 0
    text = f"{src.get('title') or ''} {src.get('summary') or ''}".lower()
    bonus = 5 if any(k in text for k in ("accredit", "인정", "standard", "기준", "advisory", "regulation", "등록", "cpe")) else 0
    return (kind_weight + bonus, recency)


def rule_based_brief(sources: list[dict], *, date: str, week_from: str) -> dict:
    """AI 없이도 읽을 수 있는 브리핑: 상위 기관 3곳의 최신 소스를 그대로 묶는다."""
    candidates = [
        s for s in sources
        if (s.get("kind") or "") != "page_change" and (s.get("summary") or s.get("title"))
    ]
    candidates.sort(key=_rule_score, reverse=True)
    points, used_agencies = [], set()
    for src in candidates:
        key = (src.get("acronym") or src.get("agency") or src.get("title") or "").upper()
        if not key or key in used_agencies:
            continue
        used_agencies.add(key)
        title = _clean(src.get("title_ko") or src.get("title") or "")[:120]
        body = _clean(src.get("summary") or src.get("title") or "")[:420]
        if not _has_hangul(body):
            body = f"{src.get('name_ko') or src.get('acronym') or ''} 공지: {src.get('title') or ''}"
        refs = [_ref_from_source(src)] if src.get("url") else []
        tag_text = f"{title} {body}"
        points.append({
            "rank": len(points) + 1,
            "tag": _guess_tag(tag_text),
            "title": title or (src.get("acronym") or "기관 소식"),
            "body": body,
            "date": src.get("date") or date,
            "refs": refs,
        })
        if len(points) >= 3:
            break
    if not points:
        points = [{
            "rank": 1, "tag": "일반·기타",
            "title": "이번 주 확인된 새 소식 없음",
            "body": "이번 주 점검에서 브리핑으로 묶을 만한 새 소식이 확인되지 않았습니다.",
            "date": date, "refs": [],
        }]
    acronyms = []
    for p in points:
        for ref in p["refs"]:
            acr = ref.get("acronym")
            if acr and acr not in acronyms:
                acronyms.append(acr)
    headline = "이번 주 주요 동향 — " + ("·".join(acronyms[:5]) if acronyms else "신규 변동 없음")
    return {
        "headline": headline,
        "points": points,
        "ikmee_note": "",
        "references": _flatten_references(points),
    }


# --------------------------------------------------------------------------- #
# 조립
# --------------------------------------------------------------------------- #
def _engine_payload(gen: ai_provider.Generation | None, ai: ai_provider.ProviderChain | None,
                    fallback_reason: str | None) -> dict:
    if gen is not None:
        if gen.engine == "Solar Pro 4":
            reason = None
        else:
            reason = gen.fallback_from or ("UPSTAGE_API_KEY 없음" if ai and not ai.upstage_key else fallback_reason)
        return {
            "engine": gen.engine,
            "engine_detail": {
                "preferred": "Solar Pro 4 (Upstage solar-pro4)",
                "used": gen.engine,
                "provider": gen.provider,
                "model": gen.model,
                "fallback": reason,
                "elapsed_ms": gen.elapsed_ms,
                "attempts": gen.attempts,
            },
        }
    reason = fallback_reason or ("UPSTAGE_API_KEY·GEMINI_API_KEY 없음" if not ai or not ai.enabled else "AI 응답 없음/형식 오류")
    return {
        "engine": "규칙 기반",
        "engine_detail": {
            "preferred": "Solar Pro 4 (Upstage solar-pro4)",
            "used": "규칙 기반",
            "provider": None,
            "model": None,
            "fallback": reason,
            "attempts": [],
        },
    }


def generate(status: dict, modu: dict | None, *, date: str, generated_at: str,
             window_days: int = 60, ai: ai_provider.ProviderChain | None = None,
             use_ai: bool = True, verbose: bool = True) -> tuple[dict, list[dict]]:
    """브리핑 JSON 과 수집한 후보 소스를 돌려준다(파일 저장은 호출자 몫)."""
    today = _parse_day(date) or datetime.now(KST).date()
    week_from = (today - timedelta(days=7)).isoformat()
    sources = collect_sources(status, modu, today, window_days)

    fallback_ikmee = build_ikmee_note(status, sources)
    indirect_note = build_indirect_note(modu)

    gen = None
    normalized = None
    fallback_reason = None
    if use_ai:
        ai = ai or ai_provider.ProviderChain()
        if ai.enabled:
            prompt = build_prompt(status, sources, date=date, week_from=week_from)
            for attempt in (1, 2):
                # Gemma 4 는 사고(thinking) 토큰을 함께 쓰므로 JSON 본문이 잘리지 않게 넉넉히 준다.
                gen = ai.generate(prompt, max_tokens=4500)
                if gen is None:
                    fallback_reason = "AI 체인 응답 없음"
                    break
                raw = ai_provider.find_json_object(gen.text, {"points"})
                normalized = normalize_brief(raw, sources, date=date, week_from=week_from)
                if normalized:
                    break
                if verbose:
                    print(f"  AI 응답이 브리핑 JSON 형식이 아님({gen.engine}, {attempt}차) — 재시도", file=sys.stderr)
                prompt = prompt + "\n\n중요: 이번에는 반드시 points 배열이 있는 JSON 객체 하나만 출력하라."
        else:
            fallback_reason = "UPSTAGE_API_KEY·GEMINI_API_KEY 없음"

    if normalized is None:
        gen = None
        rule = rule_based_brief(sources, date=date, week_from=week_from)
        headline = rule["headline"]
        points = rule["points"]
        references = rule["references"]
        ikmee_note = fallback_ikmee
        method = "rule-based"
    else:
        headline = normalized["headline"]
        points = normalized["points"]
        references = normalized["references"]
        ikmee_note = normalized["ikmee_note"] or fallback_ikmee
        method = "ai"

    engine = _engine_payload(gen, ai if use_ai else None, fallback_reason)
    if gen is not None and gen.engine == "Solar Pro 4":
        description = "status.json의 기관별 최신 동향과 modu_indirect.json의 검증 항목만을 근거로 Upstage Solar Pro 4가 작성했습니다."
    elif gen is not None:
        description = (
            f"status.json의 기관별 최신 동향과 modu_indirect.json의 검증 항목만을 근거로 "
            f"{gen.engine}가 작성했습니다(Upstage Solar Pro 4 실패로 폴백: {engine['engine_detail'].get('fallback')})."
        )
    else:
        description = "AI 엔진을 쓰지 못해 규칙 기반(원문 요약 묶기)으로 작성했습니다."

    brief = {
        "schema": 1,
        "id": f"weekly-brief-{date}",
        "title": TITLE,
        "date": date,
        "week_range": {"from": week_from, "to": date},
        "generated_at": generated_at,
        "audience": AUDIENCE,
        "headline": headline,
        "points": points,
        "ikmee_note": ikmee_note,
        "indirect_note": indirect_note,
        "note": "주간 자동 생성",
        "engine": engine["engine"],
        "engine_detail": engine["engine_detail"],
        "generation": {
            "method": method,
            "engine": engine["engine"],
            "provider": engine["engine_detail"].get("provider"),
            "model": engine["engine_detail"].get("model"),
            "fallback": engine["engine_detail"].get("fallback"),
            "attempts": engine["engine_detail"].get("attempts") or [],
            "verified_sources_only": True,
            "sources_count": len(sources),
            "description": description,
        },
        "references": references,
    }
    if verbose:
        print(
            f"브리핑 생성: 엔진={brief['engine']} "
            f"(model={engine['engine_detail'].get('model')}, "
            f"fallback={engine['engine_detail'].get('fallback')}), "
            f"소스 {len(sources)}건, 포인트 {len(points)}개"
        )
    return brief, sources


def write_brief(brief: dict, out_path: Path, mirror: bool = True) -> list[Path]:
    text = json.dumps(brief, ensure_ascii=False, indent=1) + "\n"
    written = []
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(text, encoding="utf-8")
    written.append(out_path)
    if mirror and out_path.resolve() == OUT_PATH.resolve():
        MIRROR_PATH.parent.mkdir(parents=True, exist_ok=True)
        MIRROR_PATH.write_text(text, encoding="utf-8")
        written.append(MIRROR_PATH)
    return written


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="이번 주 한평원 종합 브리핑 자동 생성")
    parser.add_argument("--status", default=str(STATUS_PATH), help="docs/data/status.json 경로")
    parser.add_argument("--modu", default=str(MODU_PATH), help="docs/data/modu_indirect.json 경로")
    parser.add_argument("--out", default=None, help="출력 경로(지정하면 미러하지 않음)")
    parser.add_argument("--date", default=None, help="기준 날짜 YYYY-MM-DD (기본 오늘 KST)")
    parser.add_argument("--window-days", type=int, default=60, help="후보 소스 기간(일)")
    parser.add_argument("--no-ai", action="store_true", help="AI 없이 규칙 기반으로만 생성")
    parser.add_argument("--dump-sources", default=None, help="수집한 후보 소스를 JSON 으로 저장(디버그)")
    args = parser.parse_args(argv)

    status_path = Path(args.status)
    if not status_path.exists():
        print(f"status.json 이 없습니다: {status_path}", file=sys.stderr)
        return 1
    status = json.loads(status_path.read_text(encoding="utf-8"))
    modu = None
    modu_path = Path(args.modu)
    if modu_path.exists():
        try:
            modu = json.loads(modu_path.read_text(encoding="utf-8"))
        except Exception as exc:  # noqa: BLE001
            print(f"modu_indirect.json 해석 실패(무시): {exc}", file=sys.stderr)

    now = datetime.now(KST)
    date = args.date or now.date().isoformat()
    generated_at = now.isoformat(timespec="seconds")

    ai = None
    if not args.no_ai:
        ai = ai_provider.ProviderChain()
        print(f"AI 체인: {ai.describe()}")

    brief, sources = generate(
        status, modu, date=date, generated_at=generated_at,
        window_days=args.window_days, ai=ai, use_ai=not args.no_ai,
    )
    if args.dump_sources:
        Path(args.dump_sources).write_text(
            json.dumps(sources, ensure_ascii=False, indent=1), encoding="utf-8"
        )
        print(f"후보 소스 저장: {args.dump_sources} ({len(sources)}건)")

    out_path = Path(args.out) if args.out else OUT_PATH
    written = write_brief(brief, out_path, mirror=args.out is None)
    for path in written:
        print(f"저장: {path} (engine={brief['engine']})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
