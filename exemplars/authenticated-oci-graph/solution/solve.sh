#!/bin/bash
set -euo pipefail
cp /solution/reference.py /app/reconcile.py
mkdir -p /app/output
python3 /app/reconcile.py /app/sample.json /app/output/sample.json
