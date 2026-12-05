# GitHub Actions에서 AI 검토하기

**Run workflow → AI 검토 포함**을 켜면 Actions가 수집 기록의 품질을 검토한 뒤 결과를 같은 HTML에 담습니다. 결과는 보고서의 **AI 검토**에서 볼 수 있습니다. 기본값은 OFF입니다.

| 보고서의 고유 HTTP(S) URL 수 | 검토 범위 |
| --- | --- |
| 1,000개 미만 | 검사 제외를 적용한 전체 |
| 1,000개 이상 | 기존 주요 키워드 일치 기록에 검사 제외를 적용한 목록 |

고유 URL 수는 검사 제외를 적용하기 전에 계산합니다. 주요 키워드 일치 기록이 없는 1,000개 이상 보고서에는 **검토 대상 없음**을 표시합니다. 수집 전용 보고서는 상태 코드가 기록되지 않은 항목을 포함할 수 있습니다.

대상을 최대 60개씩 나눈 뒤, 각 배치의 URL 기록 수, HTTP 상태 기록 건수, 상태 미기록 수, 중복 수, 4xx와 5xx 건수만 비공개 실행부와 Codex Cloud에 전달합니다. 동일한 숫자 집계에는 같은 검토 결과를 재사용합니다. 결과 화면에는 전체 집계, 검토 범위, 완료 건수, 배치별 확인 항목이 표시됩니다. 실행부가 설정되지 않았거나 시간 안에 응답을 받지 못하면 기본 HTML과 함께 완료한 배치를 저장합니다.

## 비공개 실행부 배포

1. 신뢰하는 비공개 Linux 환경에 이 저장소, Python 3.12 및 Codex CLI를 준비합니다. 컨테이너로 배포할 때는 `Dockerfile.review`를 사용합니다.
2. 실행부에서 `codex login --device-auth`로 ChatGPT 계정에 로그인하고 비공개 영속 인증 디렉터리를 설정합니다. 검토 전용 Codex Cloud 환경 ID와 브랜치를 확인합니다.
3. 실행부에 32자 이상의 무작위 `PASSIVE_REPORT_REVIEW_TOKEN`을 설정합니다. HTTPS 프록시가 `/api/report-quality`를 실행부에 전달하고 `Host` 헤더를 유지하도록 구성합니다.
4. GitHub 저장소의 Actions Secrets에 HTTPS 기본 주소를 `PASSIVE_REPORT_REVIEW_ORIGIN`으로, 동일한 토큰을 `PASSIVE_REPORT_REVIEW_TOKEN`으로 등록합니다.

실행부 시작 예시입니다. 실제 토큰은 호스팅 서비스의 비밀 설정으로 주입합니다.

```bash
python inline_review_service.py --public-origin https://review.example.com \
  --cloud-env ENV_ID --cloud-branch maim --data-dir /비공개/결과저장위치
```

컨테이너에서는 `CODEX_HOME=/auth`와 결과 디렉터리 `/data`를 UID `10001`이 읽고 쓸 수 있는 비공개 영속 볼륨으로 유지합니다. HTTPS 프록시의 응답 대기 시간은 실행부의 작업 제출 및 상태 확인을 처리할 수 있게 설정하세요. 주소 예시는 실제 배포 주소로 바꿉니다.
