#!/usr/bin/env bash
# Linux 单文件打包：PyInstaller（默认）或 Nuitka（BACKEND=nuitka，需要 gcc/patchelf）
# 用法：bash packaging/build.sh
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"
NAME="${NAME:-nginx-view}"
BACKEND="${BACKEND:-pyinstaller}"
PY="${PY:-$ROOT/.venv/bin/python}"

if [[ ! -x "$PY" ]]; then
  echo "没找到 $PY，请先 python -m venv .venv && .venv/bin/pip install -e .[pack]" >&2
  exit 1
fi

if [[ "${SKIP_FRONTEND:-0}" != "1" ]]; then
  echo "==> 构建前端"
  ( cd web && npm run build )
fi

case "$BACKEND" in
  pyinstaller)
    echo "==> PyInstaller onefile"
    unset PYTHONPATH
    "$PY" -m PyInstaller \
      --noconfirm --clean --onefile --console \
      --name "$NAME" \
      --paths "$ROOT/src" \
      --add-data "web/dist:web/dist" \
      --collect-submodules uvicorn \
      --hidden-import uvicorn.logging \
      --hidden-import uvicorn.loops.auto \
      --hidden-import uvicorn.protocols.http.auto \
      --hidden-import uvicorn.protocols.websockets.auto \
      --hidden-import uvicorn.lifespan.on \
      --exclude-module torch \
      --exclude-module tensorflow \
      --exclude-module matplotlib \
      --exclude-module numpy \
      --exclude-module pandas \
      packaging/entry.py
    echo "==> 完成：$ROOT/dist/$NAME（$(du -h "$ROOT/dist/$NAME" | cut -f1)）"
    ;;
  nuitka)
    echo "==> Nuitka onefile（首次会较慢）"
    unset PYTHONPATH
    "$PY" -m nuitka \
      --onefile --assume-yes-for-downloads \
      --output-filename="$NAME" \
      --output-dir="$ROOT/dist" \
      --include-data-dir="$ROOT/web/dist=web/dist" \
      --include-package=uvicorn \
      --include-package=fastapi \
      --include-package=aiohttp \
      --include-package=cryptography \
      --nofollow-import-to=torch \
      --nofollow-import-to=tensorflow \
      --nofollow-import-to=numpy \
      --nofollow-import-to=matplotlib \
      --nofollow-import-to=pandas \
      --remove-output \
      "$ROOT/packaging/entry.py"
    echo "==> 完成：$ROOT/dist/$NAME"
    ;;
  *)
    echo "未知 BACKEND=$BACKEND（可选 pyinstaller / nuitka）" >&2
    exit 2
    ;;
esac
