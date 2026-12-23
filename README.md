# 국제 전통·보완대체의학 교육 평가인증기관 모니터

「국가별 전통·보완대체의학 교육 평가인증기관 현황조사」(2025년 개정판)에 수록된 기관의
공식 홈페이지와 **공지·뉴스·기준(News / Notice / Standards) 페이지**를 주 1회 점검하고,
최근 소식을 한국어로 요약해 보여 주는 모니터링 도구입니다.

- 대시보드: https://beanalogue.github.io/kikom-global-monitor/
- 점검 주기: 매주 월요일 09:00 (KST) · `.github/workflows/monitor.yml` (`0 0 * * 1` UTC)
- 수동 실행: Actions 탭 → **주간 변경 모니터링** → *Run workflow*

## 무엇을 하나

1. `catalog/agencies.json`에 등록된 기관의 **공식 페이지**를 내려받습니다.
   - 일반 HTTP(requests) → 브라우저 TLS 지문(curl_cffi) → curl 순으로 시도하고,
     자바스크립트로 화면을 그리는 기관(`fetch_mode: "browser"`)은 Playwright 로 렌더링해 읽습니다.
2. 기관별 **공지·뉴스 페이지**(`news`)에서 최근 항목을 뽑습니다.
   - RSS/Atom(`mode: "feed"`) → 목록 페이지(`items`, 필요하면 CSS 선택자) → 제목/최신 글(`page`, `latest`) 순으로 시도합니다.
   - 항목마다 제목·게시일·링크를 남기고, **한국어 1~2문장 요약**을 붙입니다.
     요약은 ① 사람이 검토해 둔 요약(`data/curated_summaries.json`) → ② 직전 점검에서 만든 요약 캐시 →
     ③ AI 요약(`UPSTAGE_API_KEY`가 있으면 Upstage `Solar Pro 4` 우선, 없거나 실패하면 `GEMINI_API_KEY`의 Gemma 4) → ④ 원문 발췌 순으로 채웁니다.
3. 본문 텍스트를 정규화하고 SHA-256 해시를 계산해 직전 스냅샷과 비교합니다.
   - `core_hash`: 제목 + 메타 설명 + h1~h3 → **변경 판정 기준**
   - `text_hash`: 본문 전체 → 경미한 변동 표시
4. 새 게시물·본문 변경을 `data/changes.jsonl`에 남기고 `docs/data/status.json`을 갱신합니다.
   - **새 소식 판정**: 직전 점검 목록에 없던 항목 + 게시일이 60일 이내(날짜가 없으면 새로 나타난 것으로 인정)
     + `data/seen_items.json`에 한 번도 없던 항목. 목록 상위 몇 건만 보는 게시판에서 창이 밀리거나 순서가
     바뀌며 오래된 공지가 다시 올라와도 변경 이력에 ‘새 소식’으로 되살아나지 않습니다.
   - **게시일 파싱**: 목록 행에 붙은 첨부 파일 크기(`(1.13 MB)`)나 전시 기한(`Display upto: 23rd Nov 2026`)은
     날짜로 읽지 않습니다(인도 AYUSH ‘What's New’ 표는 게시일 열이 없고 전시 기한만 있습니다).
5. 대시보드(딥그린 `#064E3B` 공공기관 톤)는 다음 구조를 제공합니다.
   - **히어로 2단**: 제목·설명과 2×2 핵심 지표(KPI: 점검 기관 / 최근 동향 확인 / 새 소식 / 직접 확인 필요), 그 아래 한 줄 `이번 점검 요약` 상태 스트립
   - **상단 주간 종합 브리핑 카드**: `생성 엔진: Solar Pro 4`(폴백 시 `Gemma 4`) 배지
   - **권역별 세계 분포 그리드**(아시아·아메리카·유럽·아프리카·오세아니아·국제 — 클릭 시 목록 필터, 약어 점 클릭 시 프로파일 드로어) + **최근 6개월 동향 추이 SVG 막대 차트**(실측 날짜만 집계, 외부 지도 CDN 없음)
   - **기관 프로파일 우측 슬라이드 드로어**: 법적 지위·인증 주기·기준 요약·최근 타임라인·원문 링크
   - **2~3곳 나란히 비교**: 카드·비교표 체크박스 → 하단 플로팅 바 → 비교 패널
   - 보기 전환: **기관 카드** ↔ **평가인증 기준 비교표**(한평원 IKMEE를 기준선으로 맨 위에 고정)
   - 빠른 필터 프리셋: 이번 주 신규만 / 직접 확인 필요만 / 아시아 / 유럽 / 북미 / 평가주기 5년 이하
   - **7일/30일 신규 배지**, 비영어권(힌디·일본·벵골 등) 제목의 한국어 병기(`updates.items[].title_ko`)
   - 원클릭 내보내기: **리포트 인쇄/PDF**(A4 1~2장 `@media print`: KPI·브리핑·신규 변동 요약·기준 비교표·최근 동향) · **비교표 CSV 다운로드** · 목록 CSV/Markdown 복사
   - 모바일 390px 에서 가로 넘침 0
6. Actions가 `data/`·`docs/data/`를 커밋하면 GitHub Pages가 자동으로 다시 배포합니다.

`UPSTAGE_API_KEY`·`GEMINI_API_KEY`가 없어도 **수집·요약(검토본/발췌)·변경 감지·이력 기록은 그대로 동작**합니다.
키가 있으면 새 항목과 주간 다이제스트의 요약이 자동 생성됩니다.

### AI 생성 엔진: Upstage `Solar Pro 4` 우선 → `Gemma 4` 폴백

| 순서 | 엔진 | 모델 | 조건 |
| --- | --- | --- | --- |
| 1 | Upstage **Solar Pro 4** (`UPSTAGE_API_KEY`) | `solar-pro4` (응답의 스냅샷 이름 예: `solar-pro4-260806`) | 키가 있을 때 |
| 2 | Google **Gemma 4** (`GEMINI_API_KEY`) | `gemma-4-31b-it` → `gemma-4-26b-a4b-it` → `gemini-*-flash-lite` | 키가 없거나 Solar 호출이 401/402/429/5xx/타임아웃/빈 응답일 때 |
| 3 | 규칙 기반 | — | 두 키 모두 없거나 응답이 형식에 맞지 않을 때 |

- `scripts/upstage_client.py` — Upstage 공용 어댑터. 대화는 `POST /v1/chat/completions`(model `solar-pro4`),
  문서 파싱은 **`POST /v1/document-digitization`**(model `document-parse`, 표를 마크다운으로 유지)을 씁니다.
  (문서 파싱의 옛 경로 `/v1/document-parse` 는 404 이므로 쓰지 않습니다.) API 키는 로그·예외에 남기지 않습니다.
- `scripts/ai_provider.py` — 텍스트 생성 공용 체인(`ProviderChain`). `monitor.py`·`weekly_brief.py`·`compare_extract.py` 가 모두 씁니다.
- Upstage × AWS AI Initiative 무료 지원은 **2027-03-31 까지**입니다. 이후에는 저장소 Actions 시크릿에서 `UPSTAGE_API_KEY` 만 빼면
  같은 코드가 Gemma 4 무료 경로로 자동 폴백되고, 기관 이관 시에는 키만 교체하면 됩니다.
- 모델 이름은 환경변수 `UPSTAGE_MODEL`(기본 `solar-pro4`), `UPSTAGE_PARSE_MODEL`(기본 `document-parse`),
  `GEMINI_MODEL`(쉼표 구분)로 바꿀 수 있습니다.
- 요약 모델이 Gemma 4 일 때는 사고(thinking) 토큰을 함께 생성하므로 출력 한도를 넉넉히 주고,
  응답에서는 마지막 JSON 의 `summary_ko`·`topic_tag` 만 사용합니다.
  항목별로 어느 모델이 요약했는지는 `updates.items[].summary_model`·`summary_src`(`solar`/`gemma`/`curated`/…)에 남습니다.
- 주간 다이제스트의 `digest_model`·`digest_engine` 도 실제 사용한 모델·엔진을 기록합니다.

## 자동 감지용 필드 (`docs/data/status.json`)

매주 점검 결과 최상위에 아래 값이 항상 들어갑니다. 다른 자동화(예: 주간 `check.sh`)가
이 파일 하나만 읽어 신규 변동 여부를 판단할 수 있습니다.

- `generated_at`: 점검 시각(ISO 8601, KST)
- `new_count` · `latest_run_new_count`: 이번 점검의 신규 변동 합계(새 공지·뉴스 + 본문 변경)
- `news_new_count`, `page_change_count`: 각각 새 공지·뉴스, 본문 변경 건수
- `new_items`: 새로 게시된 공지·뉴스 배열(`id`, `acronym`, `name_ko`, `country`, `date`, `title`, `url`, `summary_ko`)
- `changed_pages`: 본문이 바뀐 기관 배열(`id`, `acronym`, `name_ko`, `url`, `summary_ko`)
- 기관별 `is_new_this_run`: 이번 점검에서 새 소식·변경이 있었는지(대시보드 ‘신규 변동’ 표시용)

```bash
# 신규 변동 여부만 가볍게 확인
curl -s https://beanalogue.github.io/kikom-global-monitor/data/status.json | jq '.new_count, .generated_at'
```

## 구조

```
catalog/agencies.json        기관 목록(이름·국가·역할·URL·좌표·공지뉴스 설정·한국어 설명·비교표 필드)
scripts/monitor.py           수집·정규화·해시 비교·이력 기록 + AI 요약 체인 호출
scripts/newsfeed.py          공지·뉴스 항목 추출, 요약 적용, 날짜 파싱
scripts/upstage_client.py    Upstage 공용 어댑터(Solar Pro 4 대화 · Document Parse)
scripts/ai_provider.py       텍스트 생성 체인(Solar Pro 4 우선 → Gemma 4 폴백)
scripts/weekly_brief.py      주간 종합 브리핑 자동 생성(엔진·폴백 메타데이터 포함)
scripts/compare_extract.py   비교표 필드 추출 파이프라인(Document Parse → Solar Pro 4/Gemma 4 + 인용 검증)
tests/test_upstage_pipeline.py  단위 테스트(네트워크 없음)
data/curated_summaries.json  검토된 한국어 요약·키워드·기관 동향 메모(items[].title_ko 포함)
data/seen_items.json         기관별로 한 번이라도 목록에서 본 항목 열쇠(새 소식 재판정 방지)
data/manual/{id}.json        담당자가 직접 확인한 내용(수동 기록)
data/snapshots/{id}.json     기관별 마지막 정상 본문 스냅샷(비교 기준)
data/changes.jsonl           변경 이력 원장(append-only)
data/weekly_brief.json       주간 브리핑 원본(서버 경로 docs/data/weekly_brief.json 과 동일)
docs/index.html              대시보드 (정적, status.json을 읽어 렌더링)
docs/data/status.json        최신 점검 결과 (Actions가 커밋)
docs/data/changes.json       최근 변경 이력 60건 (대시보드용)
docs/data/modu_indirect.json 접속 제한 기관 간접 확인(사람이 검증해 갱신)
docs/data/weekly_brief.json  주간 종합 브리핑(Actions가 매주 자동 생성)
```

## 기관 추가·수정

`catalog/agencies.json`의 `agencies` 배열에 항목을 추가하고 커밋하면 다음 점검부터 포함됩니다.

```json
{
  "id": "short-id",
  "name_ko": "기관명(한국어)",
  "name_en": "Official English Name",
  "acronym": "ABBR",
  "country": "국가",
  "region": "아시아 | 아메리카 | 유럽 | 아프리카 | 오세아니아 | 국제",
  "field": "분야",
  "role": "국가 인증·평가기관 | 정부 기관 | 법정 규제기관 | 민간 인증기관 | 전문직 협회 | 국제 네트워크",
  "group": "survey2025 | network | extra",
  "url": "https://...",
  "note_ko": "한국어 설명 1~2문장",
  "watch": ["인증기준", "공지"],
  "geo": {"lat": 37.5648, "lon": 126.8540, "city": "서울 강서구", "precision": "city"},
  "news": {"url": "https://.../news/", "label": "뉴스(News)", "mode": "items"}
}
```

- `geo`: 지도에 표시할 좌표. `precision`이 `city`이면 소재 도시를, `country`이면 국가 단위로 표시합니다.
  좌표가 없으면 지도에는 표시하지 않고 목록에만 나옵니다.
- `news.mode`: `feed`(RSS) · `items`(목록) · `latest`(대표 페이지의 최신 글 1건) · `page`(제목·요약 위주) · `auto`
- `news.selector`: 목록 항목의 CSS 선택자(예: `article.elementor-post`). 일반 추출이 안 될 때 지정합니다.
- `news.exclude`: 제목에서 제외할 정규식(예: 레시피 글).
- `news.browser`: `true`이면 그 페이지를 브라우저로 렌더링해 읽습니다.
- `manual_hint_ko`: 자동 확인이 막힌 기관에 대해 대시보드 상세 보기에 표시할 안내 문구.

선택 필드(특수한 접속 환경의 기관에만 사용):

- `fetch_url`: 대표 URL 대신 실제로 점검할 페이지. 대시보드에는 `url`이 표시됩니다.
- `fetch_mode`: `"browser"` 이면 Playwright 로 렌더링해 본문을 읽습니다.
- `fetch_note_ko` / `access_note_ko`: 점검 대상·차단 사유 설명.
- `alt_url` / `alt_label`: 우회 확인 경로(예: 상급 부처 소개 페이지).
- `former_acronym`: 개편 전 약어.

공개 저장소이므로 **내부 문서·예산·초안·개인정보는 넣지 않습니다.** 공개된 기관 URL과 공개 정보만 사용합니다.

## 직접 확인한 내용 반영(수동 기록)

자동 확인이 막힌 기관은 담당자가 확인한 내용을 남길 수 있습니다.

1. 대시보드에서 기관 카드 → **자세히** → **확인 내용 반영**을 누르고 날짜·제목·요약·링크를 적습니다.
2. 생성된 JSON을 복사해 `data/manual/{기관 id}.json`에 넣습니다(여러 건이면 `entries` 배열에 추가).
3. `python scripts/monitor.py --rebuild` 를 실행하면 네트워크 점검 없이 대시보드 데이터에 반영됩니다.

```json
{
  "agency_id": "ehtpa",
  "entries": [
    {
      "date": "2026-12-10",
      "title": "협회 교육기준 페이지 확인",
      "summary_ko": "교육기준 문서 개정 안내가 게시되어 있음.",
      "url": "https://ehtpa.org/",
      "source": "담당자 확인",
      "added_at": "2026-12-10T10:00:00+09:00"
    }
  ]
}
```

수동 기록은 카드와 상세 보기에서 ‘담당자 확인’으로 표시되고, 대표 요약으로 우선 사용됩니다.

## 검토된 요약 고치기

`data/curated_summaries.json`에서 기관별로 `page_summary`(기관 동향 메모), `keywords`(카드 태그),
`items`(항목별 요약)를 관리합니다. `items[].match`는 항목 제목이나 URL에 포함된 문자열이며,
대소문자·구두점을 무시하고 비교합니다.

## 모두의 AI 시범 고도화 (간접 확인·주간 브리핑)

접속 제한으로 자동 점검이 막힌 기관의 최근 60일 소식을 사람이 `bin/modu`(KT 이음큐브·SKT 에이닷올)로 조사하고
원문을 직접 확인해 `docs/data/modu_indirect.json`(서버 경로 `data/modu_indirect.json`)에 넣습니다.
대시보드는 이 파일을 **‘간접 확인 (모두의 AI)’** 배지로 타임라인·기관 카드·상세 보기에 표시하고,
항목이 없으면 ‘확인된 신규 소식 없음’ 안내 한 줄만 보여 줍니다.

주간 브리핑 `docs/data/weekly_brief.json` 은 매주 월요일 Actions 의 `주간 종합 브리핑 생성` 단계
(`python scripts/weekly_brief.py`)가 `status.json`·`modu_indirect.json` 만을 근거로 자동으로 만듭니다.
- 엔진: **Upstage Solar Pro 4 → Gemma 4 → 규칙 기반** 순으로 폴백하며, 결과 파일의
  `engine`·`engine_detail`(provider·model·fallback·attempts)에 쓴 엔진을 남깁니다.
- 대시보드 상단 브리핑 카드에 **`생성 엔진: Solar Pro 4`**(폴백 시 `Gemma 4`) 배지로 표시해 운영 투명성을 유지합니다.
- 모델이 고른 소스 ID 는 실제 수집 소스의 URL 로만 바꾸고(없는 ID 는 버림), 인용 수는 point 당 4개로 제한합니다.
- 접속 제한 기관의 간접 확인 현황(`indirect_note`)은 모델에 맡기지 않고 `modu_indirect.json` 수치로 고정합니다.
- `modu_indirect.json` 은 기존처럼 사람이 원문 확인을 거쳐 갱신합니다(`verified: true` 항목만 브리핑에 넣음).
- 원문 확인을 통과한 항목만 수록하며, 추측으로 채우지 않습니다.

### 비교표 필드 추출(`scripts/compare_extract.py`)

기관의 기준 문서 PDF 를 Document Parse 로 마크다운(표 유지)으로 읽고, Solar Pro 4(실패 시 Gemma 4)로
비교표 다섯 필드(`founded`·`accredits_ko`·`cycle_ko`·`standards_ko`·`scope_ko`)를 뽑습니다.
모델이 낸 근거 인용(`quote`)이 원문에 실제로 있는지 대조해 통과한 필드만 남기고, `--write` 를 줬을 때만
`catalog/agencies.json` 에 반영합니다(기본은 빈 필드만 채우고 `--overwrite` 로 덮어쓰기).

```bash
python scripts/compare_extract.py --agency wfme --pdf wfme_standards.pdf --save-markdown wfme.md
python scripts/compare_extract.py --agency wfme --pdf wfme_standards.pdf --write            # 빈 필드만 채움
python scripts/compare_extract.py --agency wfme --text standards.md --out result.json     # 텍스트로 바로
```

## 로컬 실행

```bash
pip install -r requirements.txt
python -m playwright install chromium      # 브라우저 렌더링 대상이 있을 때만
python scripts/monitor.py                 # 전체 점검(홈페이지 + 공지·뉴스)
python scripts/monitor.py --only inqaahe  # 한 기관만
python scripts/monitor.py --no-browser    # 브라우저 렌더링 없이
python scripts/monitor.py --no-summary    # AI 요약 없이
python scripts/monitor.py --rebuild       # 점검 없이 수동 기록·검토 요약만 반영
python scripts/weekly_brief.py            # 주간 종합 브리핑 재생성(Solar Pro 4 → Gemma 4 → 규칙 기반)
python scripts/weekly_brief.py --no-ai    # AI 없이 규칙 기반으로만 확인
python -m unittest discover -s tests -v   # 단위 테스트(네트워크·키 없음)
```

GitHub Actions 시크릿: `UPSTAGE_API_KEY`(2027-03-31까지 무료) · `GEMINI_API_KEY`(Gemma 4 무료 경로).
둘 다 없어도 수집·요약(발췌)·브리핑(규칙 기반)은 동작합니다.

첫 실행은 모든 기관이 **기준선(baseline)** 으로 저장되고, 변경 판정과 ‘새 소식’ 표시는 두 번째 실행부터 시작됩니다.

## 운영 메모

- GitHub는 저장소에 60일간 활동이 없으면 예약 워크플로우를 비활성화합니다. 이 저장소는 매주 점검 결과를 커밋하므로 활동이 끊기지 않습니다.
- 실패한 실행은 Actions 탭 → 해당 실행 → `기관 페이지 점검` 단계 로그에서 원인을 확인합니다.
- 공개 저장소입니다. 내부 예산·초안·개인정보는 넣지 않고, 공개된 기관 페이지의 본문 스냅샷만 보관합니다.

## 알려진 한계

- 자바스크립트 보안 검증(Cloudflare·F5 등)을 쓰는 기관은 헤드리스 브라우저로도 확인이 막힐 수 있어,
  대시보드에 ‘접속 제한 / 확인 불가’로 표시되고 사유가 함께 나옵니다.
- 해외 IP 접속을 차단하는 기관(예: 태국 전통의학위원회, 가나 전통의학실무위원회)은 자동 점검이 불가능합니다.
- 뉴스 전용 게시판이 없거나 목록을 스크립트로만 그리는 기관은 최근 항목 수집이 제한적이며,
  기관 동향 메모와 직접 확인 기록으로 보완합니다.
- 변경 감지와 요약은 담당자 확인을 돕는 신호입니다. 인증 기준 개정 여부의 최종 판정은 사람이 합니다.
