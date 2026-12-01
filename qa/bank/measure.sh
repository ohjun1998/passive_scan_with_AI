#!/usr/bin/env bash
set -euo pipefail
case "$1" in
  baseline) sub=bank ;;
  populated) sub=populated ;;
  *) exit 2 ;;
esac
python qa/bank/ledger.py before "$PRIVATE_FIXTURE/$sub-before"
set +e
docker run --rm --shm-size=1g --network container:site -v "$PWD:/src:ro" -v "$OUT:/out" -v "$PRIVATE_FIXTURE/sessions.json:/run/bank-sessions.json:ro" -e PASSIVE_QA_SESSIONS=/run/bank-sessions.json -e BANK_FOCUS="$1" -e BANK_OUTPUT="/out/$sub" -e APP_IMAGE_ID -e BANK_REVISION bank-qa-scanner bash -euo pipefail -c '
  socat TCP4-LISTEN:24804,bind=127.0.0.1,reuseaddr,fork TCP4:127.0.0.1:5000 &
  relay=$!
  trap "kill $relay 2>/dev/null || true" EXIT
  for i in $(seq 1 30); do
    if curl --noproxy "*" -fsS --max-time 2 -o /dev/null http://127.0.0.1:24804/; then break; fi
    sleep 1
  done
  python -u qa/bank/store_case.py'
rc=$?
set -e
python qa/bank/ledger.py after "$PRIVATE_FIXTURE/$sub-before" "$OUT/$sub/ledger.json"
exit "$rc"
