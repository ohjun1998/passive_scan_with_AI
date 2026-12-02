# passive_scan_with_AI

v8의 20개 병렬 정찰 구조와 URL별 응답 검사를 사용하는 버전입니다. HTTP 검사에서는 같은 호스트가 여러 작업에 중복 배정되지 않도록 URL을 호스트별로 묶습니다. 기준 소스는 [Passive Scan v8.0.1의 06654b9](https://github.com/ohjun1998/passive-scan_v8.0.1_pub/tree/06654b973f0f4f08fa1b021172bd23cdd08046ed)입니다. 이후 추가된 실험용 AI 워크플로 이전의 보고서 버전에서 분리했습니다.

## GitHub Actions에서 스캔 실행

[GitHub Actions 실행 화면 열기](https://github.com/ohjun1998/passive_scan_with_AI/actions/workflows/passive_recon.yml)

대상은 저장소의 **Settings → Secrets and variables → Actions → Repository secrets**에서 `TARGET_DOMAINS`에 한 줄씩 등록합니다. **Run workflow**를 열고 브랜치 `main`과 원하는 `mode`를 선택합니다. 세 모드 모두 같은 대상 설정을 사용합니다.

| Secret | 값 |
|---|---|
| `TARGET_DOMAINS` | 줄 단위 대상 호스트. `example.com` 또는 `*.example.com` |
| `ACTIONS_CRYPTO_PASSWORD` | 결과 압축 파일의 암호 |
| `DISCORD_WEBHOOK_URL` | 완료 알림용. 사용하지 않으면 비워둠 |
| `QA_VERIFICATION_TOKEN` | 선택 사항. 외부 검증에 사용할 저장소 운영자 소유의 GitHub 테스트 토큰 |

| 모드 | 운영 서비스에 발생하는 직접 요청 | 결과 |
|---|---|---|
| `full` (기본값) | Katana 크롤링, JS 다운로드, 수집된 URL의 HTTP 검사 | 이전처럼 최대 20개 작업에서 병렬 검사. 각 HTTP 검사 작업은 최대 초당 10회, 동시 연결 5개, 타임아웃 5초, 재시도 1회 |
| `collect` | 대상 웹 서버 직접 요청 0회 | 공개 아카이브와 인증서 기록 등을 조회합니다. 등록한 범위에 따라 아래 표의 보고서를 생성합니다. |
| `bounded-probe` | 수집된 호스트 중 최대 20개에 HTTPS `/` HEAD 요청 각 1회, 작업 전체 2초 간격, 5초 시간 제한, 재시도 및 리다이렉트 없음 | 첫 화면 응답 코드만 기록. HTTP 429 또는 5xx 응답 시 나머지 검사 중단 |

`full`의 **외부 자격증명 검증**(`external_verification`)은 기본 **OFF**입니다. OFF에서는 러너에서 내려받은 JavaScript를 정적으로 분석하고, 탐지한 자격증명을 미검증으로 기록합니다. OFF에서는 Discord 알림도 생략합니다. ON을 쓰려면 `QA_VERIFICATION_TOKEN`을 먼저 등록하세요. 탐지값이 등록된 테스트 토큰과 정확히 일치할 때만 그 토큰으로 GitHub API에 인증을 확인합니다. 그 밖의 탐지값은 러너 안에서만 처리합니다. OFF에서도 선택한 모드에 따른 공개 아카이브 조회, 크롤링과 HTTP 상태 확인은 진행됩니다.

`full`에서 **screenshots** 옵션은 기본적으로 꺼져 있습니다. 켜면 20개 작업에서 브라우저 캡처가 추가되어 페이지의 JavaScript와 하위 리소스 요청이 발생할 수 있습니다. 예약 실행은 설정되어 있지 않습니다. 같은 저장소의 중복 워크플로 실행은 concurrency로 제한됩니다.

운영 서비스에서 `full`을 사용할 때는 대상 소유자와 실행 시간·허용 트래픽을 합의하세요. HTTP 검사 단계의 최대 요청 속도는 **작업당 초당 10회, 작업 전체 이론상 초당 200회**이며 Katana(작업당 최대 초당 50회)와 JS 다운로드는 이 한도에 포함되지 않습니다. 여러 호스트가 같은 백엔드를 공유한다면 호스트별 분배만으로 백엔드 총량을 제어할 수 없습니다. GET 요청도 기능에 따라 데이터를 변경할 수 있으므로 수집된 경로를 자동 검사해도 안전하다고 보장할 수 없습니다. 429/503이나 오류율이 늘면 Actions 실행을 중단하세요.

| 실행 모드와 대상 설정 | **Artifacts**에서 받을 보고서 |
|---|---|
| `full` 또는 `bounded-probe` | `passive-recon-master-report-secured` |
| `collect`에 정확한 호스트 하나 등록 | `passive-domain-report-secured`. GAU, waybackurls, Wayback CDX, crt.sh 결과를 담습니다. |
| `collect`에 여러 호스트 또는 와일드카드 등록 | `passive-recon-master-report-secured`. 등록된 범위의 공개 정보를 한 보고서에 모읍니다. |
| `collect`에 프로그램 또는 제외 규칙 등록 | 수집이 허용된 정확한 호스트마다 보고서를 만듭니다. 하나면 `passive-domain-report-secured`, 둘 이상이면 `passive-domain-report-secured-0`, `passive-domain-report-secured-1` 순서로 받습니다. |

내려받은 ZIP을 풀고 내부 ZIP에 `ACTIONS_CRYPTO_PASSWORD`를 입력한 뒤 HTML을 엽니다. 보고서 보관 기간은 14일입니다.

### 단일 호스트의 공개 기록

Wayback CDX는 보관 기록 최대 2,500개, crt.sh는 인증서 기록 최대 2,000개를 검토합니다. 같은 호스트와 프로그램 규칙으로 생성한 이전 자료가 있으면 보고서에서 변경 내역을 확인할 수 있습니다.

#### 프로그램 범위 설정

`*.example.org`는 하위 호스트를 허용합니다. 루트가 프로그램 범위에 포함되면 `example.org`도 한 줄로 지정합니다. `!`는 제외를 뜻하며 허용 규칙보다 우선합니다. 여러 프로그램을 같은 저장소에서 관리할 때는 `# program: 이름`으로 구역을 나눌 수 있습니다. 소속이 다른 정확한 도메인도 같은 구역에 두면 한 자산표에서 볼 수 있습니다.

프로그램이나 제외 규칙을 쓰는 목록은 `collect`로 실행합니다. 공개 기록을 조회할 호스트는 아래 예시의 `shop.example.org`처럼 정확한 이름으로도 등록합니다. `full`과 `bounded-probe`는 정확한 호스트와 와일드카드로 구성된 일반 목록을 사용합니다.

```text
# program: Store
shop.example.org
api.partner.example
*.preview.example.org
!internal.preview.example.org
```

#### 정찰 보고서 읽기

- **경로와 입력 조합**에서 `/search?q=…`와 `/search?category=…`를 서로 다른 입력 조합으로 봅니다. 쿼리 값과 프래그먼트는 저장하지 않습니다. 행을 열면 도구, 원자료 제공처, 반환된 범위 내 처음·마지막 보관 시각을 확인할 수 있습니다. 날짜를 제공하지 않은 출처는 미기록으로 표시합니다.
- **출처별 수집 결과**는 정상·부분·실패를 구분합니다. GAU/waybackurls의 정상 종료는 도구 단위 상태입니다. 다른 출처가 실패하더라도 확보한 경로를 볼 수 있습니다. 인증서에 기재된 이름의 존재와 서비스 운영 여부는 별도로 판단합니다.
- **이전 실행과 비교**는 두 실행의 공통 정상 출처에서 새 호스트·경로와 기존 경로의 새 입력 조합을 찾습니다. 조회 실패와 정상 조회 후 미관찰을 구분합니다. 이전 정책이 다르거나 비교 자료가 없으면 신규 건수를 추정하지 않습니다.
- **업무·API 근거**는 OpenAPI(JSON/YAML), 도움말·보관 HTML, HAR, 기존 브라우저 보고서를 PC에서 읽어 문서 근거·관찰 응답·추정 후보를 연결합니다. 파일명과 항목 번호로 출처를 찾을 수 있습니다. 여러 업무가 같은 요청을 가리키면 해당 응답을 미분류로 남깁니다. 인증 헤더·본문·쿼리 값은 결과에 옮기지 않습니다. 공개 문서에는 원래 주소를 명시하고, 요약에 쓸 업무명을 지정할 때는 아래 예시와 같은 JSON을 문서와 함께 참고 자료로 전달합니다.

```json
{"passiveEvidence":1,"documents":[{"file":"help.html","url":"https://shop.example.org/help/orders","business":"주문 내역","operations":[{"method":"GET","path":"/api/orders"}]}]}
```

보관한 보고서에 참고 자료를 추가하거나 이전 HTML과 비교하려면 다음 명령을 사용합니다.

```bash
python host_inventory.py enrich --file current.html --output reviewed.html --evidence openapi.yaml --evidence sample.har --baseline previous.html
```

## 쪽빛문고의 검색·상세 보기 기록

**Run workflow → 기능별 패킷 분류**(`feature_packet_classification`)는 기본 **OFF**입니다. 체크를 끄면 해당 실행에서는 기능 기록용 브라우저를 열지 않습니다. `full`에서 체크하고 `TARGET_DOMAINS`에 쪽빛문고의 정확한 호스트를 등록하면 도서 검색과 상세 보기를 기록합니다. 다른 모드나 등록된 시나리오가 없는 대상에서는 이 단계를 건너뜁니다. 스크린샷 및 외부 전송 옵션은 별도로 선택합니다. 기록을 확인하려면 `passive-recon-master-report-secured`의 HTML에서 **기능별 요청·응답 → 업무 → 동작**을 펼치세요.

기능별 분류 중에는 데이터를 생성·수정·삭제하거나 서비스 가용성에 영향을 주는 동작을 실행하지 않습니다. 쪽빛문고 브라우저는 미리 등록한 조회 동작만 수행하며, 본문이 있는 요청이나 등록하지 않은 경로 및 쓰기 메서드는 전송 전에 차단합니다. AI에 기능 선택이나 분류를 맡길 때도 같은 금지 지침을 적용합니다. 이미 수집한 쓰기 요청은 재전송 없이 분류할 수 있습니다. 이 체크박스는 기능 기록에만 적용되며, `full`의 Katana 크롤링과 HTTP 상태 검사는 별도로 실행됩니다.

입력이나 클릭으로 실제 수신한 응답의 메서드·경로·상태, 선별한 헤더, 크기와 해시를 볼 수 있습니다. 화면 안에서만 처리된 동작은 신규 전송 0건으로 표시됩니다. 대시보드의 URL 검사 수와 기능별 응답 수는 따로 집계합니다. 이전 보고서에는 실행 당시 수집한 기록만 표시됩니다.

검색 결과를 확인하려면 **도서 검색 → 검색 클릭**을 펼치세요. 검색을 제출한 문서 요청과 화면을 그릴 때 함께 받은 CSS·JavaScript를 구분해 볼 수 있습니다. 처음 목록을 열 때와 검색을 제출할 때 모두 `/catalogue/`를 사용하므로, 새 쪽빛문고 기록에는 미리 지정한 공개 검색어 `파랑`에 한해 실제 요청의 쿼리도 표시합니다. **도서 상세 보기**에서는 선택한 책의 문서 요청을 확인할 수 있습니다.

## 보관한 브라우저 보고서에서 패킷 확인

브라우저 수집 기록이 있는 HTML에서 **기능별 요청·응답**을 열면 기능별 HTTP 메서드와 경로, 선별된 헤더, 상태, 소요 시간, 응답 크기와 SHA-256을 확인할 수 있습니다. 요청을 차단했거나 화면 검증에 실패한 경우에는 사유도 표시됩니다.

`기능 점검 범위`에서 대조 목록의 실행 확인, 확인 실패, 상태 변경 제외, 로그인 필요, 영향 미확인, 미실행 건수를 열어 근거를 확인하세요. 앱 패널에는 관찰된 UI 요소와 추가 후보도 나옵니다. 앱별 대조 목록은 검토한 버전의 일부 사용자 기능이므로 전체 사이트 기능 수와 다를 수 있습니다. 새로 관찰한 요소는 사용자 역할과 화면·패널의 문맥을 함께 기록합니다. 한 언어 메뉴의 여러 선택지는 같은 후보에서 볼 수 있고, 같은 이름의 버튼도 관찰 위치를 따라 구분할 수 있습니다. 과거 보고서에는 당시에 기록한 관찰 위치를 사용합니다.

기능별 목록에서는 업무를 펼친 다음 입력·선택·클릭을 고르면 각 실행의 요청과 응답을 확인할 수 있습니다. 화면을 처음 열 때 받은 응답은 ‘화면 진입’에 표시합니다. 해당 단계의 GET 검증 조건을 만족한 응답을 먼저 보여주고, 같은 시간에 관찰된 정적 파일과 기타 통신은 펼쳐서 확인할 수 있습니다. 각 시나리오의 판정과 단계별 근거는 ‘시나리오 실행 이력’에도 연결됩니다. 화면 확인에 성공하면 신규 전송이 0건이어도 결과에 포함됩니다.

목록 API를 시작 화면으로 열 때 `open_json_list`에 필수 필드 이름·형식과 빈 배열 허용 여부를 지정할 수 있습니다. LOOP 게시글 목록은 빈 배열도 정상이며, Juice Shop 지원 언어는 항목이 하나 이상이어야 합니다. 응답에 이미 도착한 JSON을 확인하고 결과와 건수만 기록합니다. 이전 보고서에는 본문 검증 기록이 없는 것으로 표시합니다.

상품명과 상세 링크가 반복되는 공개 카드는 같은 컨테이너·카드 구조·상세 경로 형식을 확인한 경우에 상품 상세 조회 후보로 묶습니다. 펼치면 관찰된 상품명을 볼 수 있습니다. 원래 7개 사이트 보고서를 재발행한 경우에는 고정 버전 소스에서 대조한 근거를 별도로 표시합니다.

### 패킷 분류 정확도 확인

아래 명령은 저장된 자료만 읽습니다. 첫 명령은 동작 시간대와 요청 시작 시각만으로 연결을 추정하고, 별도 정답 파일과 비교합니다. 동작이 끝난 뒤 도착한 응답, 겹치는 동작, 화면 내부에서만 처리되는 클릭도 표본에 포함합니다.

```bash
python packet_attribution.py
python packet_attribution.py --report dashboard.html --export-observations
python archived_attribution.py Passive_Scan_Seven_Apps_Action_Evidence.html --output reviewed.html
```

두 번째 명령은 직접 검토한 기록과 비교할 수 있도록 보고서에서 관찰값을 추출합니다. 새 실행에는 같은 시간 기준으로 측정한 동작 구간과 요청 시작·전송·완료 시각이 담깁니다. 세 번째 명령은 7개 사이트의 기존 실행 기록(46567867196)에 맞춰 검토한 응답을 평가합니다. 백그라운드 요청을 동작에 잘못 포함한 경우와 업무 요청을 놓친 경우를 구분합니다. 동작에 확실히 배정할 수 없는 패킷은 보류합니다.

공개 메뉴가 로그인 후에만 사용할 수 있는 기능을 가리키면 대조 목록 항목에 `"visible_to": ["public", "customer"]`를 지정할 수 있습니다. 공개 화면의 메뉴 관찰과 계정 데이터 조회를 따로 판정합니다. 보고서의 **기능별 요청·응답**에서 업무와 동작을 선택해 패킷을 볼 수 있고, 후보 요소에서 그 요소가 보였던 동작으로 이동할 수 있습니다.

## 저장된 파일로 보고서 만들기

Python 3.10 이상을 사용합니다. 브라우저 개발자 도구의 네트워크 기록을 HAR로 저장하면 GitHub Actions와 GitHub 인증 없이 이 PC에서 첫 대시보드를 만들 수 있습니다.

**Ubuntu / M5 Max** — 저장소 폴더에서 실행합니다.

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements-local.txt
.venv/bin/python local_run.py "/경로/기록.har" --open
```

**Windows PowerShell**

```powershell
py -3 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-local.txt
.\.venv\Scripts\python.exe local_run.py "C:\Reports\capture.har" --open
```

파일 경로를 생략하면 파일 선택 창이 열립니다. 화면이 없는 환경에서는 경로를 지정하세요. `--output`으로 저장 위치를 바꿀 수 있으며, 기본값은 사용자 홈의 `PassiveScanReports`입니다. 각 실행은 별도 폴더에 결과를 저장하고 마지막 줄에 HTML 경로를 출력합니다.

| 입력 | 로컬 처리 |
|---|---|
| 브라우저에서 저장한 HAR | HTTP(S) URL별 마지막 응답 상태를 기록합니다. URL 쿼리는 유지하고 사용자 인증 부분·프래그먼트·쿠키·헤더·본문은 보고서에서 제외합니다. 같은 출력 위치에 관측 호스트 집합이 일치하는 이전 HAR 결과가 있으면 상태 변화를 비교합니다. |
| 기존 결과 ZIP | Actions에서 다운로드한 바깥 ZIP과 내부 암호 ZIP을 지원합니다. 암호는 터미널에서 입력하거나 비대화형 실행 시 `PASSIVE_SCAN_ZIP_PASSWORD`로 전달합니다. |
| 기존 결과 HTML·XLSX / 압축을 푼 보고서 폴더 | 보고서 데이터를 읽어 HTML 대시보드를 생성합니다. 함께 보관된 이미지와 검토 DB도 복사합니다. |
| 원시 결과 작업 폴더 | `targets.txt`와 `results/`가 있는 폴더를 지정합니다. 선택적으로 함께 저장된 `strike_out/` 및 `previous_report/`를 읽어 HTML과 SQLite 이력을 생성합니다. |

M5에서 Halogen이 실행 중이면 같은 명령에 `--ai`를 추가하세요. 모델 주소는 이 PC의 루프백이고 기본 포트는 8731입니다. 포트 변경은 `--port`로 지정합니다. 로컬 명령은 저장된 자료를 처리합니다. 원격 수집 및 점검 모드는 기존 Actions 워크플로에 있습니다.

## HTML 결과 대시보드

완료된 실행의 결과 ZIP을 풀고 `passive_recon_report_*.html`을 브라우저에서 엽니다. URL·HTTP 상태·서브도메인·JS 파일·민감정보 기록을 검색하고 행을 선택해 상세 근거를 확인할 수 있습니다. 스크린샷은 압축을 푼 폴더의 `screenshot_report/images/`에서 읽습니다. 라이트·다크 모드와 모바일 메뉴를 지원합니다.

대시보드의 고유 URL 분포는 URL마다 마지막에 관찰한 상태를 한 번씩 셉니다. 전체 HTTP 응답 분포는 같은 URL을 반복 조회한 경우도 실제 수신 횟수대로 셉니다. 전송 전 차단과 연결 실패는 수신 건수에서 제외하며, 응답 횟수 근거가 없는 과거 보고서는 미집계로 표시합니다.

실행 이력에서 현재 보고서와 직전 HTML 보고서를 전환할 수 있습니다. 직전 결과는 복원된 보고서의 대상 범위가 현재와 일치할 때 포함됩니다. 기존 Excel 보고서는 `python report_dashboard.py 보고서.xlsx`로 변환할 수 있습니다. 수집 결과에서 보고서를 만들 때 Excel 호환본도 필요하면 기존 생성기에 `--excel` 옵션을 지정합니다.

## M5에서 로컬 검토함 열기

Halogen이 실행 중인 M5에서 저장소 폴더를 열고 다음 명령을 실행합니다. 처음 한 번 가상환경을 만들고 Excel 읽기 패키지를 설치하세요.

```bash
python3 -m venv .venv
.venv/bin/python -m pip install openpyxl
.venv/bin/python local_review.py
```

1. 파일 선택 창에서 결과 ZIP의 HTML 대시보드를 고릅니다. 터미널에서는 `.venv/bin/python local_review.py 보고서.html`로 지정할 수 있습니다.
2. 같은 폴더에 생성된 `보고서이름_review.html`에서 **AI 검토**를 엽니다. 각 묶음의 URL·담당자 메모·원본 행과 모델이 선택한 확인 항목을 조회합니다.
3. 필요한 묶음의 인계 체크박스를 선택하고 아래에 생성된 초안을 복사합니다. 검토 상태 수정은 기존 `review.py`에서 수행합니다.
4. 기존 v8.0.1 Excel 파일을 선택하면 종전의 로컬 검토함을 생성합니다.

모델에는 이전 상태, 현재 상태, 기존 판정만 전달합니다. Halogen은 기존 증거 중 무엇을 대조할지 선택합니다. URL, 추적 건수, 이전 판정과 메모는 프로그램이 보고서에서 읽습니다. 대상 사이트로 추가 요청을 보내지 않습니다. 기본 연결은 M5의 `127.0.0.1:8731`이며 `--port`로 포트를 바꿀 수 있습니다. 같은 상태와 판정 조합의 응답은 `~/.cache/passive_scan_with_AI/`(또는 `XDG_CACHE_HOME`)에서 재사용합니다. 신규 관측만 있으면 모델 호출은 0회입니다. 연결이 끊겨도 HTML을 생성하며, `--no-ai`를 추가하면 처음부터 오프라인으로 실행합니다. 생성한 HTML에는 원본 URL과 검토 메모가 포함됩니다.

## v8.0.1 개선 내용

- 외부 아카이브와 Katana가 반환한 URL을 기록하며, `full`에서는 블랙리스트 및 정적 파일 필터를 통과한 URL 전체를 HTTP 검사의 입력으로 전달합니다. 같은 호스트의 URL은 한 작업에만 들어갑니다.
- 이전 SQLite의 URL을 복원하고 현재 대상 범위에 맞는 URL만 다시 검사합니다.
- `full`에서는 JS URL의 쿼리를 보존해 파일을 다시 다운로드하고 분석합니다. 각 대상 묶음당 최대 1000개입니다. TruffleHog 비밀값 원문은 보고서에 넣지 않습니다.
- 응답 결과가 없는 URL은 `NotProbed`, 검사 결과에 상태 코드가 없는 경우는 `ProbeError`로 표시합니다. 지난 실행과 HTTP 상태가 다르면 Status Changes 시트에 기록합니다.
- Review Queue 시트가 SQLite의 수동 검토 상태를 표시합니다. 결과의 Postman GET은 URL만으로 추정한 것이므로 실제 요청 메서드와 인증 조건을 확인하세요.

## 수동 검토 상태

보고서 DB와 `review.py`를 같은 작업 디렉터리에 두고 실행합니다.

```bash
python review.py 'https://example.com/api/users/123' --status investigating --owner analyst --note '계정 간 소유권 비교'
```

상태: `unreviewed`, `investigating`, `false_positive`, `reported`. CLI는 SQLite를 수정합니다. 다음 보고서 생성 시 Review Queue에 반영되며, 다음 Actions 실행에서 이 상태를 이어가려면 수정된 `recon_history.db`를 기존 보고서 압축 파일에 다시 넣어 복원 가능한 위치에 보관해야 합니다. Actions artifact 자체는 소급 변경되지 않습니다.

## 검증

```bash
python -m unittest discover -s tests -v
python -m py_compile js_assets.py global_mixer.py safe_probe.py txt_to_excel.py review.py
bash -n collect_urls.sh scan_linkfinder.sh scan_trufflehog.sh
```

테스트는 로컬 파일과 모의 응답만 사용합니다. 전체 GitHub Actions 실행, 외부 도구 설치, 실제 대상 점검은 여기서 검증하지 않았습니다.

## 운영 시 한계

`full`은 URL 개수의 상한을 두지 않으므로 한 호스트의 URL이 매우 많으면 해당 작업이 GitHub Actions의 개별 작업 6시간 제한을 넘을 수 있습니다. Katana와 JS 다운로드 및 선택형 브라우저 캡처에는 전체 워크플로를 가로지르는 요청 예산이 없습니다. `collect`에서도 외부 공개 정보 제공자가 자체적으로 어떻게 자료를 수집했는지 이 코드가 통제할 수 없습니다. URL에서 추정한 Postman 메서드는 수동 확인이 필요합니다. URL 쿼리에는 민감한 값이 들어갈 수 있으므로 원본 DB·보고서·암호화 artifact를 제한적으로 관리하세요. 기존 ZIP 암호 방식도 강한 암호화 수단으로 간주하지 마세요.

## 이전 Excel 보고서에서 M5 로컬 LLM으로 수동 검토하기

보고서 생성이 끝난 뒤 M5에서 상태가 달라진 항목의 설명 초안을 작성하는 방법입니다. 아래 예제는 직접 실행하는 방식입니다. GitHub Actions의 `127.0.0.1`은 해당 러너를 가리키므로, 보고서를 내려받은 M5에서 Halogen에 연결하세요.

1. 보관한 v8.0.1 Excel 파일 또는 `--excel`로 저장한 `passive_recon_report_*.xlsx`를 엽니다. **🔄 Status Changes** 시트의 열은 URL, 이전 상태, 현재 상태입니다. 이 시트에는 이전 기록과 이번 관측값이 모두 있고 값이 달라진 URL만 들어갑니다. 첫 실행에서 시트가 비어 있는 것은 정상입니다. `recon_history.db`의 `probe_history`에는 URL별 최신 값이 저장되므로 전후 비교에는 해당 실행의 Excel을 사용하세요.
2. 행별로 이번 보고서에서만 쓰는 ID를 부여합니다. 예를 들어 `R17`은 **Status Changes의 17행**으로 정하고, 모델에는 ID와 두 상태만 보냅니다. 원본 URL과 검토자 메모는 Excel에 둡니다. 그룹별 건수는 피벗 테이블이나 코드로 먼저 집계하고, 모델에는 서로 다른 변화 유형의 설명을 한 번씩 맡기면 됩니다.
3. Halogen이 실행 중인 M5 터미널에서 아래 예제로 연결과 출력 형식을 확인하세요. 예제 입력은 가상 데이터입니다. 실제 보고서에서는 해당 행의 값을 사용하세요. 로컬 포트를 바꿨다면 주소도 맞춰 주세요.

```bash
curl --fail-with-body --max-time 90 --noproxy '*' \
  http://127.0.0.1:8731/v1/chat/completions \
  -H 'Content-Type: application/json' \
  --data-binary @- <<'JSON'
{
  "model": "halogen-qwen3.8-flash-next",
  "temperature": 0.1,
  "max_tokens": 400,
  "messages": [
    {"role":"system","content":"보안 보고서 검토자를 위해 한국어로 작성한다. 각 행에 id, observed, unknown 필드를 담은 JSON 배열만 출력한다. observed에는 입력에서 읽은 상태 변화만 쓴다. 원인, 권한, 취약점 여부는 두 상태만으로 판단할 수 없다. unknown에는 판단에 필요한 누락 근거를 쓴다."},
    {"role":"user","content":"[{\"id\":\"R17\",\"before\":\"403\",\"after\":\"200\"}]"}
  ]
}
JSON
```

4. 응답 본문의 `choices[0].message.content`에서 JSON 배열을 확인합니다. 위 예제라면 관측 사실은 “R17의 HTTP 응답이 403에서 200으로 바뀌었다”입니다. 두 요청의 계정, 응답 본문, 접근 정책이 없으므로 권한 변경 여부는 판단할 수 없습니다. `NotProbed`는 미검사, `ProbeError`는 유효한 상태 코드를 얻지 못한 경우로 구분하세요.
5. 반복 처리할 때는 동시 요청 1개, 호출당 10~20행부터 시작하세요. 입력 ID의 누락·중복이나 상태 불일치가 있으면 그 배치만 재검토합니다. 같은 상태 조합의 설명은 모델명·프롬프트 버전·입력 상태 조합을 키로 재사용하고, 행 ID와 건수는 코드로 붙이세요. 초안은 별도 시트에 저장하고, 담당자가 확인한 항목만 `review.py`로 반영합니다.

### 기능 존재 근거와 역할별 조회

공개 기능 카드의 제목·인접 설명과 이름이 있는 메뉴도 기록합니다. HTML에서 **기능 점검 범위**를 열면 관찰 역할, 실제 표시 문구, 관찰한 화면과 조회 단계의 통신을 확인할 수 있습니다. 앱별 **기준 업무 대조**는 `feature-baselines.json`에 별도로 정의한 주요 업무를 검사합니다. 목록에서 사라진 업무와 특정 화면의 근거가 누락된 경우를 구분합니다. 기준 목록은 해당 앱 전체 기능의 일부입니다.

VulnBank에서는 비로그인 소개 카드, 일반 사용자의 납부 양식·납부처·납부 내역, 가맹점의 결제 내역을 구분합니다. 최종 납부와 카드 청구는 제외 항목으로 남습니다. 내역은 데이터 행 또는 앱이 명시한 빈 상태 문구와 해당 조회의 성공 응답을 함께 확인합니다.

VulnBank 기록에서 준비되지 않은 역할은 **로그인 필요**로 표시됩니다. 인증 헤더, 쿠키와 응답 본문 원문은 보고서에 남기지 않습니다.
