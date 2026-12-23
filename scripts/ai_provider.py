#!/usr/bin/env python3
"""텍스트 생성 공용 체인: Upstage Solar Pro 4 우선 → Google Gemma 4(무료 경로) 폴백.

monitor.py · weekly_brief.py · compare_extract.py 가 모두 이 모듈을 쓴다.

- `UPSTAGE_API_KEY` 가 있으면 `solar-pro4` 를 먼저 부른다.
- 키가 없거나 401/402/429/5xx/타임아웃/빈 응답이면 기존 Gemma 4 체인
  (`gemma-4-31b-it` → `gemma-4-26b-a4b-it` → `gemini-*-flash-lite`)으로 자동 폴백한다.
- 둘 다 없거나 실패하면 `None` 을 돌려주고, 호출자는 규칙 기반(발췌)으로 이어 간다.

2027-03-31 이후 Upstage 무료 지원이 끝나도 `UPSTAGE_API_KEY` 만 빼면 같은 코드가
Gemma 4 경로로 그대로 돈다(기관 이관 시 키 교체만 하면 되는 구조).
"""

from __future__ import annotations

import json
import os
import re
import sys
import time
from dataclasses import dataclass, field

import requests

import upstage_client

# Gemma 4 는 추론(thinking) 토큰을 항상 함께 생성하고 thinkingBudget=0 을 받지 않는다.
# 출력 한도가 작으면 사고 과정만 잘려 JSON 본문이 사라지므로 넉넉히 준다.
AI_TIMEOUT = 150
AI_RETRY_STATUS = (429, 500, 502, 503, 504)
DEFAULT_GEMINI_MODELS = (
    "gemma-4-31b-it",
    "gemma-4-26b-a4b-it",
    "gemini-3.5-flash-lite",
    "gemini-2.5-flash-lite",
    "gemini-2.0-flash-lite",
)


@dataclass
class Generation:
    """한 번의 텍스트 생성 결과와 그 출처(어느 엔진·모델이 만들었는지)."""

    text: str
    model: str | None
    provider: str          # "upstage" | "google"
    engine: str            # "Solar Pro 4" | "Gemma 4" | "Gemini Flash Lite"
    fallback_from: str | None = None
    elapsed_ms: int = 0
    attempts: list[dict] = field(default_factory=list)


def engine_label(model: str | None) -> str:
    """모델 이름에서 화면·보고에 쓸 엔진 이름을 정한다."""
    name = (model or "").lower()
    if "solar" in name:
        return "Solar Pro 4"
    if "gemma" in name:
        return "Gemma 4"
    if "gemini" in name:
        return "Gemini Flash Lite"
    return "규칙 기반"


def summary_source(model: str | None) -> str:
    """items[].summary_src 에 남길 짧은 출처 키."""
    name = (model or "").lower()
    if "solar" in name:
        return "solar"
    if "gemma" in name:
        return "gemma"
    if "gemini" in name:
        return "gemini"
    return ""


def gemini(prompt: str, api_key: str, models: list[str] | tuple[str, ...],
           max_tokens: int = 1600) -> tuple[str | None, str | None]:
    """Gemma 4 · Gemini 소형 모델을 위에서부터 차례로 시도해 첫 응답을 쓴다.

    (과부하·쿼터 응답은 한 번 재시도한다. 기존 monitor.py 의 Gemma 4 경로를 그대로 옮겼다.)
    """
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


class ProviderChain:
    """Solar Pro 4 우선 → Gemma 4 폴백 체인."""

    def __init__(
        self,
        upstage_key: str | None = None,
        gemini_key: str | None = None,
        gemini_models: list[str] | tuple[str, ...] | None = None,
        upstage_model: str | None = None,
        max_tokens: int = 1600,
        sleep=time.sleep,
    ):
        self.upstage_key = (
            upstage_key if upstage_key is not None else os.environ.get("UPSTAGE_API_KEY", "")
        ).strip()
        self.gemini_key = (
            gemini_key if gemini_key is not None else os.environ.get("GEMINI_API_KEY", "")
        ).strip()
        self.gemini_models = list(gemini_models or DEFAULT_GEMINI_MODELS)
        self.upstage_model = (
            upstage_model or os.environ.get("UPSTAGE_MODEL", "").strip() or upstage_client.DEFAULT_MODEL
        )
        self.max_tokens = max_tokens
        self.sleep = sleep

    @property
    def enabled(self) -> bool:
        return bool(self.upstage_key or self.gemini_key)

    def describe(self) -> str:
        parts = []
        if self.upstage_key:
            parts.append(f"Solar Pro 4 우선({self.upstage_model})")
        if self.gemini_key:
            parts.append("Gemma 4 폴백" + ("" if self.upstage_key else " 단독"))
        return " → ".join(parts) if parts else "규칙 기반(키 없음)"

    def generate(self, prompt: str, *, max_tokens: int | None = None) -> Generation | None:
        """Solar Pro 4 를 먼저 시도하고, 실패하면 Gemma 4 체인으로 넘어간다."""
        tokens = max_tokens or self.max_tokens
        attempts: list[dict] = []
        fallback_reason: str | None = None

        if self.upstage_key:
            try:
                reply = upstage_client.chat(
                    prompt,
                    self.upstage_key,
                    model=self.upstage_model,
                    max_tokens=tokens,
                    sleep=self.sleep,
                )
                attempts.append({
                    "provider": "upstage", "model": reply.model, "ok": True,
                    "elapsed_ms": reply.elapsed_ms,
                })
                return Generation(
                    text=reply.text,
                    model=reply.model,
                    provider="upstage",
                    engine="Solar Pro 4",
                    fallback_from=None,
                    elapsed_ms=reply.elapsed_ms,
                    attempts=attempts,
                )
            except upstage_client.UpstageError as exc:
                fallback_reason = exc.reason()[:160]
                attempts.append({
                    "provider": "upstage", "model": self.upstage_model,
                    "ok": False, "error": fallback_reason,
                })
                print(f"  Solar Pro 4 실패({exc.code}) — Gemma 4 폴백 시도", file=sys.stderr)

        if self.gemini_key:
            started = time.time()
            text, model = gemini(prompt, self.gemini_key, self.gemini_models, max_tokens=tokens)
            elapsed_ms = int((time.time() - started) * 1000)
            if text:
                attempts.append({
                    "provider": "google", "model": model, "ok": True,
                    "elapsed_ms": elapsed_ms,
                })
                return Generation(
                    text=text,
                    model=model,
                    provider="google",
                    engine=engine_label(model),
                    fallback_from=fallback_reason,
                    elapsed_ms=elapsed_ms,
                    attempts=attempts,
                )
            attempts.append({
                "provider": "google", "model": None, "ok": False, "error": "no response",
            })
            print("  Gemma 4 체인도 응답 없음", file=sys.stderr)

        return None


def find_json_object(text: str, required_keys: set[str] | None = None) -> dict | None:
    """모델 응답에서 JSON 객체를 찾는다(코드 펜스·앞뒤 설명·사고 과정 허용).

    required_keys 가 있으면 그 키를 가진 객체를 우선한다. 없으면 가장 큰 객체를 돌려준다.
    """
    raw = (text or "").strip()
    raw = re.sub(r"```(?:json)?", "", raw).replace("```", "").replace("\u00a0", " ")
    starts = [i for i, ch in enumerate(raw) if ch == "{"]
    decoder = json.JSONDecoder()
    fallback: dict | None = None
    for start in starts:
        try:
            obj, _end = decoder.raw_decode(raw[start:])
        except Exception:  # noqa: BLE001
            continue
        if not isinstance(obj, dict):
            continue
        if not required_keys or (set(obj.keys()) & required_keys):
            return obj
        if fallback is None or len(str(obj)) > len(str(fallback)):
            fallback = obj
    if fallback is not None:
        return fallback
    # 마지막 수단: 괄호 짝을 맞춰 자른 뒤 재시도(뒤에 설명이 붙은 경우)
    ends = [i for i, ch in enumerate(raw) if ch == "}"]
    for start in starts:
        for end in reversed(ends):
            if end <= start:
                break
            try:
                obj = json.loads(raw[start:end + 1])
            except Exception:  # noqa: BLE001
                continue
            if isinstance(obj, dict):
                if not required_keys or (set(obj.keys()) & required_keys):
                    return obj
    return None
