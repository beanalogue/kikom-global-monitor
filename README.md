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
     ③ AI 요약(`GEMINI_API_KEY`가 있을 때) → ④ 원문 발췌 순으로 채웁니다.
3. 본문 텍스트를 정규화하고 SHA-256 해시를 계산해 직전 스냅샷과 비교합니다.
   - `core_hash`: 제목 + 메타 설명 + h1~h3 → **변경 판정 기준**
   - `text_hash`: 본문 전체 → 경미한 변동 표시
4. 새 게시물·본문 변경을 `data/changes.jsonl`에 남기고 `docs/data/status.json`을 갱신합니다.
   - **새 소식 판정**: 직전 점검 목록에 없던 항목 + 게시일이 60일 이내(날짜가 없으면 새로 나타난 것으로 인정)
     + `data/seen_items.json`에 한 번도 없던 항목. 목록 상위 몇 건만 보는 게시판에서 창이 밀리거나 순서가
     바뀌며 오래된 공지가 다시 올라와도 변경 이력에 ‘새 소식’으로 되살아나지 않습니다.
   - **게시일 파싱**: 목록 행에 붙은 첨부 파일 크기(`(1.13 MB)`)나 전시 기한(`Display upto: 23rd Nov 2026`)은
     날짜로 읽지 않습니다(인도 AYUSH ‘What's New’ 표는 게시일 열이 없고 전시 기한만 있습니다).
5. 대시보드는 상태 요약, **세계 지도(Leaflet + CARTO/OSM 타일)**, 기관별 카드(최근 동향·키워드),
   상세 보기, 변경 이력, **직접 확인 기록(수동 입력)** 구조를 제공합니다.
   - 보기 전환: **기관 카드** ↔ **평가인증 기준 비교표**(한평원 IKMEE를 기준선으로 맨 위 고정)
   - 빠른 필터 프리셋: 이번 주 신규만 / 직접 확인 필요만 / 아시아 / 유럽 / 북미 / 평가주기 5년 이하
   - 비영어권(힌디·일본·벵골 등) 공지 제목은 한국어 제목을 먼저, 원문은 작게 아래에 표시합니다
     (`updates.items[].title_ko`, 검토 요약에서 자동 생성)
   - 인쇄·PDF: 브라우저 인쇄에서 지도·필터·버튼을 빼고 요약 지표·IKMEE 기준선 비교표·최근 동향을 A4 1장으로 정리합니다.
6. Actions가 `data/`·`docs/data/`를 커밋하면 GitHub Pages가 자동으로 다시 배포합니다.

`GEMINI_API_KEY`가 없어도 **수집·요약(검토본/발췌)·변경 감지·이력 기록은 그대로 동작**합니다.
키가 있으면 새 항목과 주간 다이제스트의 요약이 자동 생성됩니다(무료 티어 모델 폴백).

요약 모델은 Gemma 4(`gemma-4-31b-it` → `gemma-4-26b-a4b-it`)를 먼저 쓰고, 과부하(503)·빈 응답이면
`gemini-*-flash-lite`로 넘어갑니다. Gemma 4는 사고(thinking) 토큰을 함께 생성하므로 출력 한도를
넉넉히 주고, 응답에서는 마지막 JSON의 `summary_ko`·`topic_tag`만 사용합니다.
항목별로 어느 모델이 요약했는지는 `updates.items[].summary_model`에 남습니다.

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
catalog/agencies.json        기관 목록(이름·국가·역할·URL·좌표·공지뉴스 설정·한국어 설명)
scripts/monitor.py           수집·정규화·해시 비교·이력 기록
scripts/newsfeed.py          공지·뉴스 항목 추출, 요약 적용, 날짜 파싱
data/curated_summaries.json  검토된 한국어 요약·키워드·기관 동향 메모(items[].title_ko 포함)
data/seen_items.json         기관별로 한 번이라도 목록에서 본 항목 열쇠(새 소식 재판정 방지)
data/manual/{id}.json        담당자가 직접 확인한 내용(수동 기록)
data/snapshots/{id}.json     기관별 마지막 정상 본문 스냅샷(비교 기준)
data/changes.jsonl           변경 이력 원장(append-only)
docs/index.html              대시보드 (정적, status.json을 읽어 렌더링)
docs/data/status.json        최신 점검 결과 (Actions가 커밋)
docs/data/changes.json       최근 변경 이력 60건 (대시보드용)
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

주간 브리핑 `docs/data/weekly_brief.json`은 `status.json`의 최근 변동과 `modu_indirect.json`을 바탕으로
한평원(IKMEE)이 주목할 변화 3개를 담아 상단의 **‘이번 주 한평원 종합 브리핑’** 카드(접기·펼치기)와 인쇄용 요약에 보여 줍니다.

- 두 파일은 기존 GitHub Actions 크롤링·Gemma 4 파이프라인이 건드리지 않습니다(수동 갱신).
- 원문 확인을 통과한 항목만 `verified: true`로 수록하며, 추측으로 채우지 않습니다.

## 로컬 실행

```bash
pip install -r requirements.txt
python -m playwright install chromium      # 브라우저 렌더링 대상이 있을 때만
python scripts/monitor.py                 # 전체 점검(홈페이지 + 공지·뉴스)
python scripts/monitor.py --only inqaahe  # 한 기관만
python scripts/monitor.py --no-browser    # 브라우저 렌더링 없이
python scripts/monitor.py --no-summary    # AI 요약 없이
python scripts/monitor.py --rebuild       # 점검 없이 수동 기록·검토 요약만 반영
```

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
