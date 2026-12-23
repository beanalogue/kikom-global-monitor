#!/usr/bin/env python3
"""평가인증 기준 비교표 필드 추출 파이프라인 (Document Parse → Solar Pro 4/Gemma 4).

기관의 기준 문서(PDF·이미지)를 Upstage Document Parse 로 표·구조를 유지한 마크다운으로 읽고,
Solar Pro 4(실패 시 Gemma 4 폴백)로 대시보드 '평가인증 기준 비교표'의 다섯 필드를 뽑는다.

- founded      설립 연도
- accredits_ko 인증·평가 대상
- cycle_ko     평가·인증 주기
- standards_ko 핵심 인증 기준서·편람
- scope_ko     운영 범위·영역

모델이 근거 인용(quote)을 함께 내면, 그 인용이 원문에 실제로 있는지 확인해 통과한 필드만
남긴다(지어낸 값 차단). `--write` 를 주면 catalog/agencies.json 의 해당 기관 필드를 갱신한다.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import ai_provider  # noqa: E402
import upstage_client  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
CATALOG_PATH = ROOT / "catalog" / "agencies.json"

COMPARE_FIELDS = ("founded", "accredits_ko", "cycle_ko", "standards_ko", "scope_ko")
FIELD_HINTS = {
    "founded": "설립 연도(숫자 4자리만)",
    "accredits_ko": "인증·평가 대상(과정·기관)",
    "cycle_ko": "평가·인증 주기와 재평가·모니터링 시점",
    "standards_ko": "핵심 인증 기준서·편람의 이름",
    "scope_ko": "운영 범위·평가 영역",
}
EMPTY_VALUES = {"", "null", "none", "n/a", "na", "없음", "미상", "미확인", "-", "—"}


def _clean(text) -> str:
    return " ".join(str(text or "").replace("\u00a0", " ").split())


def _norm(text: str) -> str:
    text = _clean(text).lower()
    text = re.sub(r"[\u200b-\u200d\ufeff]", "", text)
    return text


def verify_quote(quote: str, document: str, min_len: int = 12) -> bool:
    """인용이 원문에 실제로 있는지 확인한다(공백 정규화, 대소문자 무시)."""
    q = _norm(quote)
    if len(q) < min_len:
        return False
    return q in _norm(document)


def build_extract_prompt(agency: dict, document_text: str, max_chars: int = 16000) -> str:
    doc = _clean(document_text)[:max_chars]
    fields = "\n".join(f'- {f}: {FIELD_HINTS[f]}' for f in COMPARE_FIELDS)
    return (
        "너는 한의학교육 평가인증기관의 국제 비교표를 만드는 연구 보조원이다.\n"
        f"기관: {agency.get('name_ko') or agency.get('id')} ({agency.get('acronym') or ''}, {agency.get('country') or ''})\n\n"
        "아래 기관 문서(마크다운, 표 포함)에서 비교표의 다섯 필드를 뽑아라.\n"
        "```\n" + doc + "\n```\n\n"
        "각 필드는 {\"value\": \"한국어로 정리한 값(표 칸에 들어갈 정도로 짧게, 최대 120자)\", "
        "\"quote\": \"문서에 그대로 있는 근거 문장(원문 언어 그대로, 최소 15자)\"} 형식으로 쓴다.\n"
        "문서에 명시되지 않은 필드는 null 로 둔다. 추측하거나 외부 지식으로 채우지 않는다.\n"
        "값은 반드시 quote 에 적은 문장만으로 뒷받침되어야 한다.\n"
        + fields + "\n\n"
        "출력은 아래 형식의 JSON 객체 하나만. 설명·코드 펜스·머리말 금지.\n"
        '{"founded": {"value": "...", "quote": "..."}, "accredits_ko": null, '
        '"cycle_ko": null, "standards_ko": null, "scope_ko": null}'
    )


def extract_compare_fields(document_text: str, agency: dict,
                           ai: ai_provider.ProviderChain | None = None,
                           max_tokens: int = 1600) -> dict:
    """문서 텍스트에서 비교표 필드를 뽑고, 원문 인용이 확인된 필드만 통과시킨다."""
    ai = ai or ai_provider.ProviderChain()
    if not ai.enabled:
        return {
            "fields": {}, "evidence": {}, "unverified": [],
            "engine": None, "model": None, "provider": None, "fallback": "UPSTAGE_API_KEY·GEMINI_API_KEY 없음",
            "attempts": [],
        }
    prompt = build_extract_prompt(agency, document_text)
    gen = ai.generate(prompt, max_tokens=max_tokens)
    if gen is None:
        return {
            "fields": {}, "evidence": {}, "unverified": [],
            "engine": None, "model": None, "provider": None, "fallback": "AI 응답 없음",
            "attempts": [],
        }
    raw = ai_provider.find_json_object(gen.text, set(COMPARE_FIELDS)) or {}
    fields: dict[str, str] = {}
    evidence: dict[str, str] = {}
    unverified: list[dict] = []
    for field in COMPARE_FIELDS:
        item = raw.get(field)
        if item is None:
            continue
        if isinstance(item, dict):
            value = _clean(item.get("value") or item.get("text") or item.get("value_ko") or "")
            quote = _clean(item.get("quote") or item.get("evidence") or "")
        elif isinstance(item, str):
            value, quote = _clean(item), ""
        else:
            continue
        if value.strip().lower() in EMPTY_VALUES:
            continue
        if quote and verify_quote(quote, document_text):
            fields[field] = value[:160]
            evidence[field] = quote[:300]
        else:
            unverified.append({"field": field, "value": value[:160], "quote": quote[:300]})
    return {
        "fields": fields,
        "evidence": evidence,
        "unverified": unverified,
        "engine": gen.engine,
        "model": gen.model,
        "provider": gen.provider,
        "fallback": gen.fallback_from,
        "attempts": gen.attempts,
        "elapsed_ms": gen.elapsed_ms,
    }


def _pdf_text_fallback(pdf_path: Path) -> str | None:
    """Document Parse 를 쓸 수 없을 때 로컬 PDF 텍스트 추출(선택: PyMuPDF 가 있으면)."""
    try:
        import fitz  # type: ignore  # PyMuPDF
    except Exception:  # noqa: BLE001
        return None
    try:
        doc = fitz.open(str(pdf_path))
        return "\n".join(page.get_text() for page in doc)
    except Exception:  # noqa: BLE001
        return None


def extract_from_pdf(pdf_path: str | Path, agency: dict,
                     ai: ai_provider.ProviderChain | None = None,
                     *, mode: str = "auto", ocr: str = "auto",
                     parse_model: str | None = None,
                     save_markdown: str | Path | None = None) -> dict:
    """PDF → Document Parse(마크다운) → 비교표 필드 추출."""
    path = Path(pdf_path)
    if not path.exists():
        raise FileNotFoundError(f"PDF 없음: {path}")
    ai = ai or ai_provider.ProviderChain()
    parsed = None
    parse_error = None
    if ai.upstage_key:
        try:
            parsed = upstage_client.document_parse(
                path, ai.upstage_key, model=parse_model, mode=mode, ocr=ocr
            )
        except upstage_client.UpstageError as exc:
            parse_error = exc.reason()
    else:
        parse_error = "UPSTAGE_API_KEY 없음"

    if parsed is not None:
        document_text = parsed.get("markdown") or parsed.get("text") or ""
        if save_markdown:
            Path(save_markdown).parent.mkdir(parents=True, exist_ok=True)
            Path(save_markdown).write_text(document_text, encoding="utf-8")
        parse_meta = {
            "engine": "Document Parse",
            "model": parsed.get("model"),
            "pages": parsed.get("pages"),
            "chars": len(document_text),
            "elapsed_ms": parsed.get("elapsed_ms"),
            "source": "upstage-document-digitization",
        }
    else:
        document_text = _pdf_text_fallback(path) or ""
        parse_meta = {
            "engine": "로컬 PDF 텍스트(PyMuPDF)" if document_text else None,
            "model": None,
            "pages": None,
            "chars": len(document_text),
            "error": parse_error,
        }

    if not document_text.strip():
        return {
            "agency": agency.get("id"),
            "fields": {}, "evidence": {}, "unverified": [],
            "parse": parse_meta,
            "engine": None, "model": None, "provider": None,
            "error": parse_error or "문서 텍스트를 얻지 못했습니다",
        }

    result = extract_compare_fields(document_text, agency, ai)
    result["agency"] = agency.get("id")
    result["parse"] = parse_meta
    result["document_chars"] = len(document_text)
    return result


def apply_to_catalog(catalog_path: str | Path, agency_id: str, fields: dict,
                     overwrite: bool = False) -> dict:
    """catalog/agencies.json 의 해당 기관 비교표 필드를 갱신한다.

    기본은 비어 있는 필드만 채우고, overwrite=True 이면 기존 값도 바꾼다.
    """
    path = Path(catalog_path)
    catalog = json.loads(path.read_text(encoding="utf-8"))
    agency = next((a for a in catalog.get("agencies") or [] if a.get("id") == agency_id), None)
    if agency is None:
        raise KeyError(f"catalog 에 기관이 없습니다: {agency_id}")
    applied = {}
    for field, value in fields.items():
        if field not in COMPARE_FIELDS or not value:
            continue
        if not overwrite and agency.get(field):
            continue
        agency[field] = value
        applied[field] = value
    if applied:
        path.write_text(json.dumps(catalog, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    return applied


def _load_agency(catalog_path: Path, agency_id: str) -> dict | None:
    if not catalog_path.exists():
        return None
    try:
        catalog = json.loads(catalog_path.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return None
    return next((a for a in catalog.get("agencies") or [] if a.get("id") == agency_id), None)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="평가인증 기준 비교표 필드 추출(Document Parse → Solar Pro 4/Gemma 4)")
    parser.add_argument("--agency", required=True, help="기관 id (catalog/agencies.json)")
    parser.add_argument("--pdf", help="기관 기준 문서 PDF 경로")
    parser.add_argument("--text", help="이미 텍스트로 뽑아 둔 문서 경로(.md/.txt)")
    parser.add_argument("--catalog", default=str(CATALOG_PATH), help="catalog/agencies.json 경로")
    parser.add_argument("--mode", default="auto", choices=("auto", "standard", "enhanced"), help="Document Parse 모드")
    parser.add_argument("--ocr", default="auto", choices=("auto", "force"), help="Document Parse OCR 모드")
    parser.add_argument("--save-markdown", help="Document Parse 마크다운을 저장할 경로")
    parser.add_argument("--out", help="추출 결과 JSON 저장 경로")
    parser.add_argument("--write", action="store_true", help="catalog/agencies.json 에 반영")
    parser.add_argument("--overwrite", action="store_true", help="기존 비교표 필드도 덮어쓰기")
    args = parser.parse_args(argv)

    if not args.pdf and not args.text:
        parser.error("--pdf 또는 --text 중 하나가 필요합니다")

    catalog_path = Path(args.catalog)
    agency = _load_agency(catalog_path, args.agency) or {
        "id": args.agency, "name_ko": args.agency, "acronym": args.agency.upper(), "country": "",
    }
    ai = ai_provider.ProviderChain()
    print(f"AI 체인: {ai.describe()}", file=sys.stderr)

    if args.text:
        document_text = Path(args.text).read_text(encoding="utf-8")
        result = extract_compare_fields(document_text, agency, ai)
        result["agency"] = args.agency
        result["document_chars"] = len(document_text)
    else:
        result = extract_from_pdf(args.pdf, agency, ai, mode=args.mode, ocr=args.ocr,
                                  save_markdown=args.save_markdown)
        if args.save_markdown:
            print(f"마크다운 저장: {args.save_markdown}", file=sys.stderr)
        if result.get("error"):
            print(f"문서 파싱 실패: {result['error']}", file=sys.stderr)

    payload = {
        "agency": args.agency,
        "fields": result.get("fields") or {},
        "evidence": result.get("evidence") or {},
        "unverified": result.get("unverified") or [],
        "engine": result.get("engine"),
        "model": result.get("model"),
        "provider": result.get("provider"),
        "fallback": result.get("fallback"),
        "parse": result.get("parse"),
        "document_chars": result.get("document_chars"),
    }
    text = json.dumps(payload, ensure_ascii=False, indent=1)
    if args.out:
        Path(args.out).write_text(text + "\n", encoding="utf-8")
        print(f"저장: {args.out}", file=sys.stderr)
    print(text)

    if args.write:
        applied = apply_to_catalog(catalog_path, args.agency, payload["fields"], overwrite=args.overwrite)
        print(f"catalog 반영: {applied or '변경 없음'}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
