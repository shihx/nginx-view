#!/usr/bin/env bash
# nginx-view 启动器（Linux / macOS）。判断逻辑都在 scripts/boot.py，这里只找 Python。
# 用法：./start.sh --port 8000 --host 0.0.0.0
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
  cat <<'EOF'
[x] 没找到 Python 3.11+。三种办法任选：
    1. 装 Python：Ubuntu/Debian `sudo apt install python3`，CentOS `sudo dnf install python3`
    2. 用打包版：bash packaging/build.sh 生成 dist/nginx-view，拷过来直接跑
    3. 用 Docker：docker compose up -d
    详细诊断：python3 scripts/boot.py --doctor
EOF
  exit 1
fi

exec "$PY" "scripts/ctl.py" start "$@"
