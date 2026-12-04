#!/bin/bash
mkdir -p /logs/verifier
cd /tests

# Portal disks are small. Drop agent temp junk before grading (keep the deliverable).
# Leave gate redirect logs (/tmp/agent.log, /tmp/verify.log) alone.
find /tmp -mindepth 1 -maxdepth 1 ! -name 'agent.log' ! -name 'verify.log' -exec rm -rf {} + 2>/dev/null || true
find /app -xdev -type f \( -name '*.rdb' -o -name '*.jsonl' \) ! -path '/app/data/*' ! -path '/app/output/*' -delete 2>/dev/null || true

python3 -I -m pytest -p no:cacheprovider --rootdir=/tests --confcutdir=/tests \
  --ctrf /logs/verifier/ctrf.json /tests/test_outputs.py -q --tb=line

if [ $? -eq 0 ]; then
  echo 1 > /logs/verifier/reward.txt
else
  echo 0 > /logs/verifier/reward.txt
fi
