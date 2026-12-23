#!/usr/bin/env python3
"""Upstage Solar Pro 4 · Document Parse · Gemma 4 폴백 파이프라인 단위 테스트(네트워크 없음).

실행: python -m unittest discover -s tests -v
"""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import ai_provider  # noqa: E402
import compare_extract  # noqa: E402
import upstage_client  # noqa: E402
import weekly_brief  # noqa: E402


class FakeResponse:
    def __init__(self, status_code=200, payload=None, text=""):
        self.status_code = status_code
        self._payload = payload
        self.text = text if text else json.dumps(payload or {}, ensure_ascii=False)

    def json(self):
        if self._payload is None:
            raise ValueError("no json")
        return self._payload


def chat_payload(content="안녕하세요", model="solar-pro4-260806"):
    return {
        "model": model,
        "choices": [{"message": {"role": "assistant", "content": content}}],
        "usage": {"prompt_tokens": 10, "completion_tokens": 5},
    }


class UpstageClientTests(unittest.TestCase):
    def test_chat_success_uses_solar_pro4(self):
        captured = {}

        def fake_post(url, headers=None, json=None, timeout=None):
            captured.update(url=url, headers=headers, json=json, timeout=timeout)
            return FakeResponse(200, chat_payload("파이프라인 연결 정상"))

        with mock.patch.object(upstage_client.requests, "post", side_effect=fake_post):
            reply = upstage_client.chat("테스트", "up_test_key", max_tokens=64)
        self.assertEqual(reply.text, "파이프라인 연결 정상")
        self.assertEqual(reply.model, "solar-pro4-260806")
        self.assertEqual(reply.engine, "Solar Pro 4")
        self.assertEqual(captured["url"], "https://api.upstage.ai/v1/chat/completions")
        self.assertEqual(captured["json"]["model"], "solar-pro4")
        self.assertEqual(captured["json"]["max_tokens"], 64)
        self.assertEqual(captured["headers"]["Authorization"], "Bearer up_test_key")

    def test_chat_401_raises_without_leaking_key(self):
        secret = "up_secret_should_not_appear"
        body = {"error": {"message": f"Invalid API key {secret}"}}
        with mock.patch.object(upstage_client.requests, "post", return_value=FakeResponse(401, body)):
            with self.assertRaises(upstage_client.UpstageError) as ctx:
                upstage_client.chat("테스트", secret)
        self.assertEqual(ctx.exception.code, "http_401")
        self.assertNotIn(secret, str(ctx.exception))
        self.assertIn("[redacted]", str(ctx.exception))

    def test_chat_retries_429_then_succeeds(self):
        responses = [FakeResponse(429, {"error": {"message": "rate limit"}}), FakeResponse(200, chat_payload("ok"))]
        with mock.patch.object(upstage_client.requests, "post", side_effect=responses) as post, \
                mock.patch.object(upstage_client.time, "sleep", return_value=None):
            reply = upstage_client.chat("테스트", "up_key", retries=1, sleep=lambda _s: None)
        self.assertEqual(reply.text, "ok")
        self.assertEqual(post.call_count, 2)

    def test_chat_timeout_raises(self):
        import requests as real_requests
        with mock.patch.object(upstage_client.requests, "post", side_effect=real_requests.Timeout()):
            with self.assertRaises(upstage_client.UpstageError) as ctx:
                upstage_client.chat("테스트", "up_key", retries=0)
        self.assertEqual(ctx.exception.code, "timeout")

    def test_missing_key_raises_no_key(self):
        with self.assertRaises(upstage_client.UpstageError) as ctx:
            upstage_client.chat("테스트", "")
        self.assertEqual(ctx.exception.code, "no_key")

    def test_document_parse_sends_multipart_to_document_digitization(self):
        payload = {
            "api": "2.0",
            "model": "document-parse-260930",
            "content": {"markdown": "# Title\n\n| A | B |\n| --- | --- |\n| 1 | 2 |", "text": "Title"},
            "elements": [{"page": 1}, {"page": 2}],
            "usage": {"pages": 2},
        }
        captured = {}

        def fake_post(url, headers=None, files=None, data=None, timeout=None):
            captured.update(url=url, headers=headers, files=files, data=data)
            return FakeResponse(200, payload)

        with mock.patch.object(upstage_client.requests, "post", side_effect=fake_post):
            result = upstage_client.document_parse(b"%PDF-1.4", "up_key", filename="sample.pdf")

        self.assertEqual(captured["url"], "https://api.upstage.ai/v1/document-digitization")
        self.assertEqual(captured["data"]["model"], "document-parse")
        self.assertEqual(captured["data"]["output_formats"], '["markdown", "text"]')
        self.assertEqual(captured["files"]["document"][0], "sample.pdf")
        self.assertIn("| A | B |", result["markdown"])
        self.assertEqual(result["model"], "document-parse-260930")
        self.assertEqual(result["pages"], 2)

    def test_document_parse_404(self):
        with mock.patch.object(upstage_client.requests, "post", return_value=FakeResponse(404, {"error": {"message": "404 page not found"}})):
            with self.assertRaises(upstage_client.UpstageError) as ctx:
                upstage_client.document_parse(b"%PDF-1.4", "up_key", retries=0)
        self.assertEqual(ctx.exception.code, "http_404")


class ProviderChainTests(unittest.TestCase):
    def test_solar_success(self):
        chain = ai_provider.ProviderChain(upstage_key="up_key", gemini_key="", sleep=lambda _s: None)
        with mock.patch.object(upstage_client, "chat", return_value=upstage_client.ChatResult(
                text="solar 답", model="solar-pro4-260806", elapsed_ms=123)):
            gen = chain.generate("프롬프트")
        self.assertEqual(gen.engine, "Solar Pro 4")
        self.assertEqual(gen.provider, "upstage")
        self.assertEqual(gen.model, "solar-pro4-260806")
        self.assertIsNone(gen.fallback_from)

    def test_fallback_to_gemma4_after_solar_failure(self):
        chain = ai_provider.ProviderChain(upstage_key="bad_key", gemini_key="gem_key")
        with mock.patch.object(upstage_client, "chat", side_effect=upstage_client.UpstageError(
                "인증 실패 (HTTP 401)", status=401, code="http_401")), \
                mock.patch.object(ai_provider, "gemini", return_value=("gemma 답", "gemma-4-31b-it")):
            gen = chain.generate("프롬프트")
        self.assertEqual(gen.engine, "Gemma 4")
        self.assertEqual(gen.provider, "google")
        self.assertEqual(gen.model, "gemma-4-31b-it")
        self.assertIn("http_401", gen.fallback_from)
        self.assertEqual(len(gen.attempts), 2)
        self.assertFalse(gen.attempts[0]["ok"])
        self.assertTrue(gen.attempts[1]["ok"])

    def test_no_keys_returns_none(self):
        chain = ai_provider.ProviderChain(upstage_key="", gemini_key="")
        self.assertFalse(chain.enabled)
        self.assertIsNone(chain.generate("프롬프트"))

    def test_gemma_only_when_no_upstage_key(self):
        chain = ai_provider.ProviderChain(upstage_key="", gemini_key="gem_key")
        with mock.patch.object(ai_provider, "gemini", return_value=("gemma 답", "gemma-4-26b-a4b-it")):
            gen = chain.generate("프롬프트")
        self.assertEqual(gen.engine, "Gemma 4")
        self.assertIsNone(gen.fallback_from)

    def test_find_json_object_handles_prose_and_fences(self):
        text = "사고 과정...\n```json\n{\"summary_ko\": \"요약\", \"topic_tag\": \"인증기준·편람\"}\n```\n끝."
        obj = ai_provider.find_json_object(text, {"summary_ko"})
        self.assertEqual(obj["summary_ko"], "요약")
        self.assertIsNone(ai_provider.find_json_object("JSON 아님", {"summary_ko"}))


def sample_status():
    return {
        "generated_at": "2026-12-21T12:29:54+09:00",
        "summary": {"total": 3, "ok": 2, "error": 1, "changed": 1, "new_items": 2},
        "changed_pages": [
            {"id": "ikmee", "acronym": "IKMEE", "name_ko": "한국한의학교육평가원", "url": "https://www.ikmee.or.kr/",
             "summary_ko": "KAS2022 자체평가는 상시 입력 방식으로 운영된다는 이용 안내를 게시했습니다."},
            {"id": "chea", "acronym": "CHEA", "name_ko": "미국 고등교육인증심의회", "url": "https://www.chea.org/",
             "summary_ko": "미국 교육부가 새로운 협상 규칙 제정 위원회 구성을 발표했습니다."},
        ],
        "new_items": [
            {"id": "chea", "acronym": "CHEA", "name_ko": "미국 고등교육인증심의회", "date": "2026-12-15",
             "title": "Action Alert: Department Announces New Negotiated Rulemaking Committee",
             "title_ko": None, "url": "https://www.chea.org/action-alert",
             "summary_ko": "미국 교육부가 새로운 협상 규칙 제정 위원회 구성을 발표했습니다."},
            {"id": "atms", "acronym": "ATMS", "name_ko": "호주 전통의학협회", "date": "2026-12-18",
             "title": "TGA Warns of Health Risks from IV Wellness Infusions", "title_ko": None,
             "url": "https://www.atms.com.au/tga-warns",
             "summary_ko": "호주 TGA가 건강 증진 목적의 정맥 주사 사용에 따른 건강 위험성을 경고했습니다."},
        ],
        "agencies": [
            {"id": "chea", "acronym": "CHEA", "name_ko": "미국 고등교육인증심의회", "updates": {"items": [
                {"date": "2026-12-15", "title": "Action Alert", "url": "https://www.chea.org/action-alert",
                 "summary_ko": "미국 교육부가 새로운 협상 규칙 제정 위원회 구성을 발표했습니다."},
                {"date": "2020-01-01", "title": "Old news", "url": "https://www.chea.org/old",
                 "summary_ko": "오래된 소식입니다."},
            ]}},
            {"id": "ikmee", "acronym": "IKMEE", "name_ko": "한국한의학교육평가원", "updates": {"items": []}},
            {"id": "cmba", "acronym": "CMBA", "name_ko": "호주 중의학위원회", "updates": {"items": [
                {"date": None, "title": "Do you need to do one of the following", "url": "https://cmba.example/x",
                 "summary_ko": "안내 문구입니다."},
            ]}},
        ],
    }


def sample_modu():
    return {
        "target_agencies": [
            {"acronym": "TMPC", "outcome": "indirect", "indirect_items": 1},
            {"acronym": "APQN", "outcome": "no_news", "indirect_items": 0},
            {"acronym": "WFME", "outcome": "covered_in_status", "indirect_items": 0},
        ],
        "items": [
            {"agency": "cmba", "acronym": "CMBA", "agency_name_ko": "호주 중의학위원회", "date": "2026-12-09",
             "title": "Quarterly registration data released", "title_ko": "분기별 등록 데이터 공개",
             "summary": "호주 중의학위원회가 분기별 등록 데이터를 공개했습니다.",
             "source_url": "https://www.chinesemedicineboard.gov.au/news/q", "verified": True},
        ],
    }


class WeeklyBriefTests(unittest.TestCase):
    def test_collect_sources_filters_old_and_junk(self):
        from datetime import date
        sources = weekly_brief.collect_sources(sample_status(), sample_modu(), date(2026, 12, 23), 60)
        urls = {s["url"] for s in sources}
        self.assertIn("https://www.ikmee.or.kr/", urls)          # IKMEE 자체 점검 포함
        self.assertNotIn("https://www.chea.org/", urls)          # 다른 기관 page_change 는 제외
        self.assertNotIn("https://www.chea.org/old", urls)       # 60일 밖
        self.assertIn("https://www.chinesemedicineboard.gov.au/news/q", urls)  # 간접 확인
        self.assertNotIn("https://cmba.example/x", urls)         # 안내 문구 제목
        ids = [s["id"] for s in sources]
        self.assertEqual(ids, [f"S{i}" for i in range(1, len(sources) + 1)])

    def test_indirect_note_counts(self):
        note = weekly_brief.build_indirect_note(sample_modu())
        self.assertIn("3곳 중 1곳(TMPC)", note)
        self.assertIn("간접 확인 소식 1건", note)
        self.assertIn("1곳(APQN)은 확인된 신규 소식이 없습니다", note)
        self.assertIn("WFME는 기존 주간 점검 피드", note)

    def test_normalize_brief_validates_ids_and_caps_refs(self):
        from datetime import date
        sources = weekly_brief.collect_sources(sample_status(), sample_modu(), date(2026, 12, 23), 60)
        raw = {
            "headline": "테스트 주간 브리핑",
            "points": [
                {"rank": 9, "tag": "면허·등록 규제·기준", "title": "첫째 소식", "body": "호주 TGA가 경고했습니다.",
                 "date": "2026-12-18", "source_ids": ["S2", "S4", "S9", "S7", "S6"]},
                {"tag": "국제 인정", "title": "없는 소스", "body": "지어낸 소식입니다.", "source_ids": ["S999"]},
            ],
            "ikmee_note": "한평원 소식입니다.",
        }
        normalized = weekly_brief.normalize_brief(raw, sources, date="2026-12-23", week_from="2026-12-16")
        self.assertEqual(len(normalized["points"]), 1)
        point = normalized["points"][0]
        self.assertEqual(point["rank"], 1)
        self.assertLessEqual(len(point["refs"]), 4)
        self.assertTrue(all(r["url"] for r in point["refs"]))
        self.assertIn("간접", point["body"])  # 간접 소스 포함 시 문장 보강

    def test_generate_rule_based_without_ai(self):
        brief, sources = weekly_brief.generate(
            sample_status(), sample_modu(), date="2026-12-23",
            generated_at="2026-12-23T12:00:00+09:00", ai=None, use_ai=False, verbose=False,
        )
        self.assertEqual(brief["engine"], "규칙 기반")
        self.assertEqual(brief["engine_detail"]["used"], "규칙 기반")
        self.assertEqual(brief["id"], "weekly-brief-2026-12-23")
        self.assertGreaterEqual(len(brief["points"]), 1)
        self.assertIn("한평원 자체 점검", brief["ikmee_note"])
        self.assertTrue(brief["references"])
        self.assertEqual(brief["generation"]["method"], "rule-based")

    def test_generate_uses_solar_and_maps_refs(self):
        sources = weekly_brief.collect_sources(sample_status(), sample_modu(),
                                                __import__("datetime").date(2026, 12, 23), 60)
        first, second = sources[0], sources[1]
        model_json = {
            "headline": "이번 주 국제 평가인증 동향",
            "points": [{"tag": "고등교육 질보증", "title": "핵심 변화", "body": "미국 교육부가 위원회 구성을 발표했습니다.",
                        "date": "2026-12-15", "source_ids": [first["id"], second["id"]]}],
            "ikmee_note": "한평원 관련 소식입니다.",
        }
        chain = ai_provider.ProviderChain(upstage_key="up_key", gemini_key="")
        gen = ai_provider.Generation(
            text=json.dumps(model_json, ensure_ascii=False), model="solar-pro4-260806",
            provider="upstage", engine="Solar Pro 4", elapsed_ms=100,
            attempts=[{"provider": "upstage", "model": "solar-pro4-260806", "ok": True}],
        )
        with mock.patch.object(chain, "generate", return_value=gen):
            brief, _ = weekly_brief.generate(
                sample_status(), sample_modu(), date="2026-12-23",
                generated_at="2026-12-23T12:00:00+09:00", ai=chain, use_ai=True, verbose=False,
            )
        self.assertEqual(brief["engine"], "Solar Pro 4")
        self.assertEqual(brief["generation"]["model"], "solar-pro4-260806")
        self.assertEqual(brief["points"][0]["refs"][0]["url"], first["url"])
        self.assertEqual(brief["points"][0]["date"], "2026-12-15")

    def test_generate_falls_back_to_gemma_when_solar_fails(self):
        sources = weekly_brief.collect_sources(sample_status(), sample_modu(),
                                                __import__("datetime").date(2026, 12, 23), 60)
        model_json = {
            "headline": "Gemma 폴백 브리핑",
            "points": [{"tag": "고등교육 질보증", "title": "핵심 변화",
                        "body": "미국 교육부가 새로운 위원회 구성을 발표했습니다.",
                        "date": "2026-12-15", "source_ids": [sources[0]["id"]]}],
            "ikmee_note": "한평원 관련 소식입니다.",
        }
        chain = ai_provider.ProviderChain(upstage_key="bad_key", gemini_key="gem_key")
        with mock.patch.object(upstage_client, "chat", side_effect=upstage_client.UpstageError(
                "인증 실패 (HTTP 401)", status=401, code="http_401")), \
                mock.patch.object(ai_provider, "gemini", return_value=(json.dumps(model_json, ensure_ascii=False), "gemma-4-31b-it")):
            brief, _ = weekly_brief.generate(
                sample_status(), sample_modu(), date="2026-12-23",
                generated_at="2026-12-23T12:00:00+09:00", ai=chain, use_ai=True, verbose=False,
            )
        self.assertEqual(brief["engine"], "Gemma 4")
        self.assertEqual(brief["engine_detail"]["model"], "gemma-4-31b-it")
        self.assertIn("http_401", brief["engine_detail"]["fallback"])
        self.assertEqual(brief["points"][0]["refs"][0]["acronym"], sources[0]["acronym"])

    def test_write_brief_mirrors_only_default_path(self):
        brief = {"schema": 1, "engine": "규칙 기반", "points": []}
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "weekly_brief.json"
            written = weekly_brief.write_brief(brief, out, mirror=True)
            self.assertEqual(len(written), 1)
            self.assertEqual(json.loads(out.read_text(encoding="utf-8"))["engine"], "규칙 기반")


class CompareExtractTests(unittest.TestCase):
    SAMPLE = (
        "The National Board of Traditional Medicine Education (NBTME) was established in 1998.\n"
        "It accredits undergraduate and graduate programs in traditional medicine.\n"
        "Accreditation is reviewed every 5 years; a monitoring report is required after 2 years.\n"
        "The core standards are the TME-2024 Accreditation Standards and the Evaluator Handbook."
    )

    def test_verify_quote(self):
        self.assertTrue(compare_extract.verify_quote("established in   1998", self.SAMPLE))
        self.assertFalse(compare_extract.verify_quote("established in 2001", self.SAMPLE))
        self.assertFalse(compare_extract.verify_quote("too short", self.SAMPLE))

    def test_extract_compare_fields_keeps_only_verified(self):
        gen = ai_provider.Generation(
            text=json.dumps({
                "founded": {"value": "1998", "quote": "The National Board of Traditional Medicine Education (NBTME) was established in 1998."},
                "cycle_ko": {"value": "5년 주기", "quote": "Accreditation is reviewed every 5 years; a monitoring report is required after 2 years."},
                "standards_ko": {"value": "TME-2024", "quote": "지어낸 인용 문장입니다 정말"},
                "scope_ko": None,
            }, ensure_ascii=False),
            model="solar-pro4-260806", provider="upstage", engine="Solar Pro 4",
        )
        chain = ai_provider.ProviderChain(upstage_key="up_key", gemini_key="")
        agency = {"id": "nb", "name_ko": "샘플위원회", "acronym": "NB", "country": "한국"}
        with mock.patch.object(chain, "generate", return_value=gen):
            result = compare_extract.extract_compare_fields(self.SAMPLE, agency, chain)
        self.assertEqual(result["fields"]["founded"], "1998")
        self.assertEqual(result["fields"]["cycle_ko"], "5년 주기")
        self.assertNotIn("standards_ko", result["fields"])
        self.assertEqual([u["field"] for u in result["unverified"]], ["standards_ko"])
        self.assertEqual(result["engine"], "Solar Pro 4")

    def test_apply_to_catalog_only_fills_empty_unless_overwrite(self):
        with tempfile.TemporaryDirectory() as tmp:
            catalog = Path(tmp) / "agencies.json"
            catalog.write_text(json.dumps({"agencies": [
                {"id": "wfme", "founded": "1972"},
                {"id": "chea"},
            ]}, ensure_ascii=False, indent=1), encoding="utf-8")
            applied = compare_extract.apply_to_catalog(catalog, "wfme", {"founded": "1988", "cycle_ko": "10년"})
            self.assertEqual(applied, {"cycle_ko": "10년"})
            data = json.loads(catalog.read_text(encoding="utf-8"))
            self.assertEqual(data["agencies"][0]["founded"], "1972")
            self.assertEqual(data["agencies"][0]["cycle_ko"], "10년")
            applied2 = compare_extract.apply_to_catalog(catalog, "wfme", {"founded": "1988"}, overwrite=True)
            self.assertEqual(applied2, {"founded": "1988"})

    def test_extract_from_pdf_uses_document_parse_markdown(self):
        parse_payload = {"markdown": self.SAMPLE, "text": self.SAMPLE, "model": "document-parse-260930",
                         "pages": 1, "elapsed_ms": 900}
        chain = ai_provider.ProviderChain(upstage_key="up_key", gemini_key="")
        gen = ai_provider.Generation(
            text=json.dumps({"founded": {"value": "1998", "quote": "established in 1998."}}),
            model="solar-pro4-260806", provider="upstage", engine="Solar Pro 4",
        )
        agency = {"id": "nb", "name_ko": "샘플위원회", "acronym": "NB", "country": "한국"}
        with tempfile.TemporaryDirectory() as tmp:
            pdf = Path(tmp) / "sample.pdf"
            pdf.write_bytes(b"%PDF-1.4 test")
            with mock.patch.object(upstage_client, "document_parse", return_value=parse_payload) as dp, \
                    mock.patch.object(chain, "generate", return_value=gen):
                result = compare_extract.extract_from_pdf(pdf, agency, chain)
            dp.assert_called_once()
        self.assertEqual(result["fields"]["founded"], "1998")
        self.assertEqual(result["parse"]["engine"], "Document Parse")
        self.assertEqual(result["parse"]["pages"], 1)
        self.assertEqual(result["parse"]["source"], "upstage-document-digitization")


if __name__ == "__main__":
    unittest.main()
