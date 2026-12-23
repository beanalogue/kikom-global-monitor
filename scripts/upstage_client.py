#!/usr/bin/env python3
"""Upstage REST API 공용 어댑터 — Solar Pro 4(대화) · Document Parse(문서 구조화 추출).

- Solar Pro 4 : POST https://api.upstage.ai/v1/chat/completions   (model: solar-pro4)
- Document Parse : POST https://api.upstage.ai/v1/document-digitization (model: document-parse)

Upstage × AWS AI Initiative 로 2027-03-31 까지 Solar Pro 4 · Document Parse 는 무료다.
(별칭 document-parse 는 현재 document-parse-260930 을 가리킨다. 문서 파싱의 옛 경로
`/v1/document-parse` 는 404 이므로 쓰지 않고, 공식 동기 경로 `/v1/document-digitization` 만 쓴다.)

`UPSTAGE_API_KEY` 는 인자 또는 환경변수로만 받고, 오류 메시지·로그·예외에 값을 남기지 않는다.
키가 없거나 401/402/429/5xx/타임아웃이면 `UpstageError` 가 나고, 상위 파이프라인(ai_provider)이
Gemma 4 무료 경로로 폴백한다.
"""

from __future__ import annotations

import json
import os
import time
from dataclasses import dataclass, field
from pathlib import Path

import requests

UPSTAGE_BASE = "https://api.upstage.ai/v1"
CHAT_URL = f"{UPSTAGE_BASE}/chat/completions"
DOCUMENT_PARSE_URL = f"{UPSTAGE_BASE}/document-digitization"

# 모델 별칭(alias)을 쓴다. 응답에 실제 스냅샷 이름(ex. solar-pro4-260806)이 오면 함께 기록한다.
DEFAULT_MODEL = "solar-pro4"
DEFAULT_PARSE_MODEL = "document-parse"
RETRY_STATUS = (429, 500, 502, 503, 504)
DEFAULT_TIMEOUT = 120
DEFAULT_PARSE_TIMEOUT = 180

_STATUS_LABEL = {
    400: "잘못된 요청",
    401: "인증 실패",
    402: "사용 한도/결제 필요",
    403: "접근 거부",
    404: "엔드포인트 없음",
    413: "문서가 너무 큼",
    429: "호출 한도 초과",
    500: "서버 오류",
    502: "게이트웨이 오류",
    503: "서버 과부하",
    504: "게이트웨이 시간 초과",
}


class UpstageError(RuntimeError):
    """Upstage 호출 실패. 공개 가능한 상태코드·사유만 담고 API 키는 담지 않는다."""

    def __init__(self, message: str, *, status: int | None = None, code: str | None = None):
        super().__init__(message)
        self.status = status
        if code:
            self.code = code
        elif status is not None:
            self.code = f"http_{status}"
        else:
            self.code = "error"

    def reason(self) -> str:
        return f"{self.code}: {self}"


@dataclass
class ChatResult:
    text: str
    model: str
    provider: str = "upstage"
    engine: str = "Solar Pro 4"
    elapsed_ms: int = 0
    usage: dict = field(default_factory=dict)


def api_key_from_env() -> str:
    return os.environ.get("UPSTAGE_API_KEY", "").strip()


def _error_from_response(status: int, body: str, key: str) -> UpstageError:
    """응답 본문에서 사람이 읽을 메시지를 뽑는다(키가 섞이면 지운다)."""
    detail = ""
    try:
        data = json.loads(body)
        err = data.get("error")
        if isinstance(err, dict):
            detail = str(err.get("message") or "")
        elif err:
            detail = str(err)
        else:
            detail = str(data.get("message") or "")
    except Exception:  # noqa: BLE001
        detail = (body or "").strip()[:200]
    if key:
        detail = detail.replace(key, "[redacted]")
    detail = " ".join(detail.split())[:180]
    label = _STATUS_LABEL.get(status, "호출 실패")
    message = f"{label} (HTTP {status})" + (f": {detail}" if detail else "")
    return UpstageError(message, status=status, code=f"http_{status}")


def chat(
    prompt: str,
    api_key: str | None = None,
    *,
    model: str | None = None,
    system: str | None = None,
    max_tokens: int = 1600,
    temperature: float = 0.2,
    timeout: int = DEFAULT_TIMEOUT,
    retries: int = 1,
    sleep=time.sleep,
) -> ChatResult:
    """Solar Pro 4 대화 호출. 성공하면 첫 응답을, 실패하면 UpstageError 를 던진다."""
    key = (api_key if api_key is not None else api_key_from_env()).strip()
    if not key:
        raise UpstageError("UPSTAGE_API_KEY 없음", code="no_key")
    model = (model or os.environ.get("UPSTAGE_MODEL", "").strip() or DEFAULT_MODEL)
    messages = []
    if system:
        messages.append({"role": "system", "content": system})
    messages.append({"role": "user", "content": prompt})
    payload = {
        "model": model,
        "messages": messages,
        "temperature": temperature,
        "max_tokens": max_tokens,
    }
    headers = {"Authorization": f"Bearer {key}", "Content-Type": "application/json"}

    last_error: UpstageError | None = None
    for attempt in range(retries + 1):
        started = time.time()
        try:
            resp = requests.post(CHAT_URL, headers=headers, json=payload, timeout=timeout)
        except requests.Timeout:
            last_error = UpstageError("응답 시간 초과", code="timeout")
        except Exception as exc:  # noqa: BLE001 - 네트워크 오류는 폴백 사유로 남긴다
            last_error = UpstageError(f"연결 오류({type(exc).__name__})", code="network")
        else:
            elapsed_ms = int((time.time() - started) * 1000)
            if resp.status_code == 200:
                try:
                    data = resp.json()
                except Exception as exc:  # noqa: BLE001
                    raise UpstageError(f"응답 해석 실패({type(exc).__name__})", status=200, code="bad_json")
                choices = data.get("choices") or []
                message = (choices[0].get("message") if choices else None) or {}
                content = message.get("content") or ""
                if isinstance(content, list):
                    content = "".join(
                        part.get("text", "") for part in content if isinstance(part, dict)
                    )
                text = str(content).strip()
                if not text:
                    raise UpstageError("빈 응답", status=200, code="empty")
                resolved_model = str(data.get("model") or model)
                return ChatResult(
                    text=text,
                    model=resolved_model,
                    elapsed_ms=elapsed_ms,
                    usage=data.get("usage") or {},
                )
            last_error = _error_from_response(resp.status_code, resp.text, key)
            if resp.status_code in RETRY_STATUS and attempt < retries:
                sleep(min(5.0, 1.0 + attempt * 2))
                continue
            raise last_error
        # 예외(타임아웃·연결 오류)는 한 번만 더 시도한다.
        if attempt < retries:
            sleep(min(5.0, 1.0 + attempt * 2))
            continue
        raise last_error or UpstageError("호출 실패")

    raise last_error or UpstageError("호출 실패")


def _read_document(source, filename: str | None) -> tuple[bytes, str]:
    """파일 경로·bytes·파일 객체에서 (데이터, 파일명)을 꺼낸다."""
    if isinstance(source, (str, Path)):
        path = Path(source)
        data = path.read_bytes()
        name = filename or path.name
    elif isinstance(source, (bytes, bytearray)):
        data = bytes(source)
        name = filename or "document.pdf"
    elif hasattr(source, "read"):
        data = source.read()
        if isinstance(data, str):
            data = data.encode("utf-8")
        name = filename or Path(str(getattr(source, "name", "") or "document.pdf")).name
    else:
        raise TypeError("source 는 파일 경로, bytes, 파일 객체 중 하나여야 합니다")
    if not data:
        raise UpstageError("빈 문서", code="empty_document")
    return data, name


def document_parse(
    source,
    api_key: str | None = None,
    *,
    filename: str | None = None,
    model: str | None = None,
    mode: str = "auto",
    ocr: str = "auto",
    output_formats: tuple[str, ...] | list[str] = ("markdown", "text"),
    timeout: int = DEFAULT_PARSE_TIMEOUT,
    retries: int = 1,
    sleep=time.sleep,
) -> dict:
    """Document Parse 로 PDF·이미지를 표·구조를 유지한 마크다운/텍스트로 뽑는다.

    mode: "auto"(페이지별 standard/enhanced 자동) | "standard" | "enhanced"
    ocr : "auto"(이미지 문서만 OCR) | "force"(스캔 PDF 대비 항상 OCR)

    반환: {markdown, text, html, model, api, pages, elements, usage, elapsed_ms}
    """
    key = (api_key if api_key is not None else api_key_from_env()).strip()
    if not key:
        raise UpstageError("UPSTAGE_API_KEY 없음", code="no_key")
    data, name = _read_document(source, filename)
    model = (model or os.environ.get("UPSTAGE_PARSE_MODEL", "").strip() or DEFAULT_PARSE_MODEL)
    form = {
        "model": model,
        "mode": mode,
        "ocr": ocr,
        "output_formats": json.dumps(list(output_formats)),
        "coordinates": "false",
    }
    headers = {"Authorization": f"Bearer {key}"}
    files = {"document": (name, data)}

    last_error: UpstageError | None = None
    for attempt in range(retries + 1):
        started = time.time()
        try:
            resp = requests.post(
                DOCUMENT_PARSE_URL, headers=headers, files=files, data=form, timeout=timeout
            )
        except requests.Timeout:
            last_error = UpstageError("문서 파싱 응답 시간 초과", code="timeout")
        except Exception as exc:  # noqa: BLE001
            last_error = UpstageError(f"문서 파싱 연결 오류({type(exc).__name__})", code="network")
        else:
            elapsed_ms = int((time.time() - started) * 1000)
            if resp.status_code == 200:
                try:
                    payload = resp.json()
                except Exception as exc:  # noqa: BLE001
                    raise UpstageError(f"문서 파싱 응답 해석 실패({type(exc).__name__})", status=200, code="bad_json")
                content = payload.get("content") or {}
                elements = payload.get("elements") or []
                pages = max((int(e.get("page") or 0) for e in elements), default=0) or None
                return {
                    "markdown": str(content.get("markdown") or ""),
                    "text": str(content.get("text") or ""),
                    "html": str(content.get("html") or ""),
                    "model": str(payload.get("model") or model),
                    "api": payload.get("api"),
                    "pages": pages,
                    "elements": elements,
                    "usage": payload.get("usage") or {},
                    "elapsed_ms": elapsed_ms,
                }
            last_error = _error_from_response(resp.status_code, resp.text, key)
            if resp.status_code in RETRY_STATUS and attempt < retries:
                sleep(min(5.0, 1.0 + attempt * 2))
                continue
            raise last_error
        if attempt < retries:
            sleep(min(5.0, 1.0 + attempt * 2))
            continue
        raise last_error or UpstageError("문서 파싱 실패")

    raise last_error or UpstageError("문서 파싱 실패")


def document_parse_markdown(source, api_key: str | None = None, **kwargs) -> str:
    """Document Parse 결과 중 마크다운 본문만 돌려주는 편의 함수."""
    result = document_parse(source, api_key, **kwargs)
    return result.get("markdown") or result.get("text") or ""
