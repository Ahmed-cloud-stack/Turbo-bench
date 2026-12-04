#!/usr/bin/env bash
set -uo pipefail
mkdir -p /logs/verifier
export PYTHONDONTWRITEBYTECODE=1
STATUS=1
if id -u nobody >/dev/null 2>&1 && [ "$(id -u)" = "0" ]; then
  su -s /bin/sh nobody -c 'PYTHONDONTWRITEBYTECODE=1 python3 /tests/verify.py'
  STATUS=$?
else
  python3 /tests/verify.py
  STATUS=$?
fi
if [ "$STATUS" -eq 0 ]; then
  echo 1 > /logs/verifier/reward.txt
else
  echo 0 > /logs/verifier/reward.txt
fi
exit 0
