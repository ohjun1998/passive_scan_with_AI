#!/bin/bash
set -euo pipefail
exec python3 "$(dirname "$0")/secret_findings.py" "${1:?작업 그룹이 필요합니다}"
