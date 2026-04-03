#!/bin/sh
set -e
PORT=8099
if [ -f /data/options.json ]; then
  PORT=$(python3 -c "import json; print(int(json.load(open('/data/options.json')).get('port', 8099)))" 2>/dev/null || echo 8099)
fi
exec python3 -m uvicorn main:app --host 0.0.0.0 --port "$PORT"
