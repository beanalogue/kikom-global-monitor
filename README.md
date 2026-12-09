# 국제 전통·보완대체의학 교육 평가인증기관 모니터

「국가별 전통·보완대체의학 교육 평가인증기관 현황조사」(2025년 개정판)에 수록된 기관의
공식 홈페이지를 주 1회 점검하고, 공지·인증기준·교육과정 관련 변경을 기록하는 모니터링 도구입니다.

- 대시보드: https://beanalogue.github.io/kikom-global-monitor/
- 점검 주기: 매주 월요일 09:00 (KST) · `.github/workflows/monitor.yml` (`0 0 * * 1` UTC)
- 수동 실행: Actions 탭 → **주간 변경 모니터링** → *Run workflow*

## 무엇을 하나

1. `catalog/agencies.json`에 등록된 기관의 **공식 페이지**를 내려받습니다.
   - 일반 HTTP(requests) → 브라우저 TLS 지문(curl_cffi) → curl 순으로 시도하고,
     자바스크립트로 화면을 그리는 기관(`fetch_mode: "browser"`)은 Playwright 로 렌더링해 읽습니다.
2. 스크립트·스타일·메뉴·바닥글을 걷어낸 본문 텍스트를 정규화하고 SHA-256 해시를 계산합니다.
   - `core_hash`: 제목 + 메타 설명 + h1~h3 → **변경 판정 기준**
   - `text_hash`: 본문 전체 → 경미한 변동 표시
3. 직전 스냅샷(`data/snapshots/{id}.json`)과 다르면 `changed`로 표시하고 변경 발췌를 만듭니다.
4. `data/changes.jsonl`에 이력을 남기고 `docs/data/status.json`을 갱신합니다.
5. Actions가 `data/`·`docs/data/`를 커밋하면 GitHub Pages가 자동으로 다시 배포합니다.

`GEMINI_API_KEY`가 없어도 **수집·해시 비교·변경 감지·이력 기록은 100% 동작**합니다.
키가 있으면 변경된 기관마다 한국어 3줄 요약과 주간 다이제스트를 생성합니다(무료 티어 모델 폴백).

## 구조

```
catalog/agencies.json        기관 목록(이름·국가·역할·URL·한국어 설명·감시 항목)
scripts/monitor.py           수집·정규화·해시 비교·이력 기록
                             (requests + curl_cffi + curl + Playwright, BeautifulSoup)
docs/index.html              대시보드 (정적, status.json을 읽어 렌더링)
docs/data/status.json        최신 점검 결과 (Actions가 커밋)
docs/data/changes.json       최근 변경 이력 60건 (대시보드용)
data/snapshots/{id}.json     기관별 마지막 정상 본문 스냅샷(비교 기준)
data/changes.jsonl           변경 이력 원장(append-only)
.github/workflows/monitor.yml  주간 실행 + 수동 실행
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
  "watch": ["인증기준", "공지"]
}
```

선택 필드(특수한 접속 환경의 기관에만 사용):

- `fetch_url`: 대표 URL 대신 실제로 점검할 페이지(예: 뉴스 RSS). 대시보드에는 `url` 이 표시됩니다.
- `fetch_mode`: `"browser"` 이면 Playwright 로 렌더링해 본문을 읽습니다(자바스크립트 화면, 보안 검증 통과 필요).
- `fetch_note_ko`: 카드에 표시할 점검 대상 설명(예: “공지·뉴스(RSS) 페이지를 점검합니다.”).
- `access_note_ko`: 자동 점검이 막힌 이유를 카드에 표시합니다.
- `alt_url` / `alt_label`: 우회 확인 경로(예: 상급 부처 소개 페이지).
- `former_acronym`: 개편 전 약어(검색과 카드 표기에 사용).

- `group`: `survey2025`(현황조사 21개 기관) · `network`(INQAAHE 등 국제 네트워크) · `extra`(참고 기관)
- 공개 저장소이므로 **내부 문서·예산·초안·개인정보는 넣지 않습니다.** 공개된 기관 URL과 공개 정보만 사용합니다.

## Gemini 요약 켜기 (선택)

1. Google AI Studio에서 무료 API 키 발급
2. 저장소 → **Settings → Secrets and variables → Actions → New repository secret**
3. 이름 `GEMINI_API_KEY`, 값에 키 입력
4. 필요하면 `GEMINI_MODEL` 변수로 모델 고정 (예: `gemini-2.5-flash-lite`)

키는 Secrets에만 두고 **저장소 파일·커밋·대시보드에 절대 넣지 않습니다.**

## 로컬 실행

```bash
pip install -r requirements.txt
python -m playwright install chromium      # 브라우저 렌더링 대상이 있을 때만
python scripts/monitor.py                 # 전체 점검
python scripts/monitor.py --only inqaahe  # 한 기관만
python scripts/monitor.py --limit 5 --no-summary
python scripts/monitor.py --no-browser    # 브라우저 렌더링 없이(자바스크립트 사이트는 수동 확인으로 남김)
```

첫 실행은 모든 기관이 **기준선(baseline)** 으로 저장되고, 변경 판정은 두 번째 실행부터 시작됩니다.

## 운영 메모

- 첫 실행은 모든 기관이 기준선(baseline)으로 저장되고, 변경 판정은 두 번째 실행부터 시작됩니다.
- GitHub는 저장소에 60일간 활동이 없으면 예약 워크플로우를 비활성화합니다. 이 저장소는 매주 점검 결과를 커밋하므로 활동이 끊기지 않습니다.
- 실패한 실행은 Actions 탭 → 해당 실행 → `기관 페이지 점검` 단계 로그에서 원인을 확인합니다(기관별 오류는 대시보드에도 표시됩니다).
- 공개 저장소입니다. 내부 예산·초안·개인정보는 넣지 않고, 공개된 기관 페이지의 본문 스냅샷만 보관합니다.

## 알려진 한계

- 자바스크립트 보안 검증(Cloudflare·F5 등)을 쓰는 기관은 헤드리스 브라우저로도 확인이 막힐 수 있어,
  대시보드에 ‘접속 제한 / 확인 불가’로 표시되고 사유가 함께 나옵니다.
- 해외 IP 접속을 차단하는 기관(예: 태국 전통의학위원회)은 자동 점검이 불가능합니다.
- 도메인이 사라지거나 이전한 기관은 `catalog/agencies.json`의 URL을 새 주소로 갱신해야 합니다.
- 변경 감지는 담당자 확인을 돕는 신호입니다. 인증 기준 개정 여부의 최종 판정은 사람이 합니다.
