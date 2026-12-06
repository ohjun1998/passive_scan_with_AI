# 보고서에서 ChatGPT에 질문하기

Passive Scan HTML 보고서를 로컬 뷰어로 열면 오른쪽 아래 **보고서에 질문**에서 ChatGPT에 질문하고 답변을 볼 수 있습니다. GitHub Actions에서 받은 ZIP을 사용한다면 먼저 HTML을 압축 해제하세요.

```bash
python -m pip install -r requirements-report-chat.txt
python report_chat.py "/경로/passive_recon_report_20261206_1200.html"
```

1. 브라우저에서 **보고서에 질문 → ChatGPT로 로그인**을 엽니다.
2. OpenAI 로그인 화면에서 사용할 계정과 ChatGPT 플랜 사용 권한을 승인합니다. 계정에서 플랜 사용 권한을 제공해야 답변을 받을 수 있습니다.
3. 보고서로 돌아와 `이전 실행보다 5xx가 늘었어?` 또는 `HTTP 상태 미기록이 몇 건이야?`처럼 질문합니다. 답변 아래에 집계 근거가 표시됩니다.

지원 범위는 저장된 URL 수, 중복, HTTP 상태 확인·미기록, 2xx·3xx·4xx·5xx 및 같은 대상과 실행 모드의 보관된 이전 기록 비교입니다. HTTP 집계는 URL 목록에 기록된 상태 기준입니다. 필요한 이전 실행이나 수치가 없는 경우 질문창에 표시됩니다.

뷰어는 `127.0.0.1`에서 열리고 도구를 실행한 기기에서 사용합니다. 브라우저가 자동으로 열리지 않으면 `--no-browser`를 추가한 뒤 터미널에 표시된 주소를 여세요. `Ctrl+C`로 종료할 수 있습니다. ChatGPT 인증은 실행 중인 프로세스의 메모리에 유지되므로 새로 실행하면 다시 로그인합니다.

질문 종류는 기기에서 판별합니다. ChatGPT에는 지원되는 질문 종류와 답변에 필요한 숫자만 전달합니다. 저장된 HTML 파일, 원래 입력한 질문 문장, URL, 도메인, 응답 본문 및 로그인 정보는 모델 입력에 포함되지 않습니다. [OpenAI의 오픈소스 앱용 ChatGPT 로그인 안내](https://developers.openai.com/siwc/token-sharing-open-source)
