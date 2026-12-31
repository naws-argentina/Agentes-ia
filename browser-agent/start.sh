#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
PORT="${PORT:-8000}"
if python - "$PORT" <<'PY'
import socket, sys
s = socket.socket()
s.settimeout(1)
try:
    s.connect(("127.0.0.1", int(sys.argv[1])))
    print("Prospection server already listening")
    raise SystemExit(0)
except OSError:
    raise SystemExit(1)
finally:
    s.close()
PY
then
  exit 0
fi
nohup python -m uvicorn app:app --host 0.0.0.0 --port "$PORT" >> /tmp/browser-agent.log 2>&1 &
for attempt in $(seq 1 30); do
  if python - "$PORT" <<'PY'
import socket, sys
s = socket.socket()
s.settimeout(1)
try:
    s.connect(("127.0.0.1", int(sys.argv[1])))
except OSError:
    raise SystemExit(1)
finally:
    s.close()
PY
  then
    echo "Prospection server ready on port $PORT"
    exit 0
  fi
  sleep 1
done
echo "Prospection server did not start; recent log follows:" >&2
tail -n 80 /tmp/browser-agent.log >&2 || true
exit 1
