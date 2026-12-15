#!/usr/bin/env bash
# nginx-view reload（Linux / macOS）= nginx -s reload：重建配置快照，不断开在途连接。
set -uo pipefail

cd "$(dirname "$0")" || exit 1

PY=""
for cand in "${PYTHON:-}" python3.13 python3.12 python3.11 python3 python; do
  [ -z "$cand" ] && continue
  command -v "$cand" >/dev/null 2>&1 || continue
  if "$cand" -c 'import sys;raise SystemExit(0 if sys.version_info>=(3,11) else 1)' >/dev/null 2>&1; then
    PY="$cand"
    break
  fi
done

if [ -z "$PY" ]; then
  echo "[x] 没找到 Python 3.11+，无法发送重载指令。"
  exit 1
fi

exec "$PY" "scripts/ctl.py" reload "$@"
