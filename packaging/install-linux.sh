#!/usr/bin/env bash
# Linux 安装脚本：把二进制装成 systemd 服务（需 root）
# 用法：sudo bash packaging/install-linux.sh dist/nginx-view
set -euo pipefail

BIN="${1:-dist/nginx-view}"
APP_DIR=/opt/nginx-view
DATA_DIR=/var/lib/nginx-view
CONF_DIR=/etc/nginx-view
UNIT=/etc/systemd/system/nginx-view.service
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

[[ -f "$BIN" ]] || { echo "找不到二进制：$BIN（先 bash packaging/build.sh）" >&2; exit 1; }
[[ "$(id -u)" == "0" ]] || { echo "需要 root：sudo bash $0 $BIN" >&2; exit 1; }

echo "==> 创建用户与目录"
id nginxview >/dev/null 2>&1 || useradd --system --home "$DATA_DIR" --shell /usr/sbin/nologin nginxview
install -d -o nginxview -g nginxview -m 0750 "$DATA_DIR"
install -d -o nginxview -g nginxview -m 0750 "$DATA_DIR/data"
install -d -m 0755 "$APP_DIR" "$CONF_DIR"

echo "==> 安装二进制"
install -m 0755 "$BIN" "$APP_DIR/nginx-view"

echo "==> 安装 unit 与环境文件"
install -m 0644 "$ROOT/packaging/nginx-view.service" "$UNIT"
if [[ ! -f "$CONF_DIR/nginx-view.env" ]]; then
  install -m 0644 "$ROOT/packaging/nginx-view.env" "$CONF_DIR/nginx-view.env"
  echo "    已写入默认 $CONF_DIR/nginx-view.env"
fi

echo "==> 启动"
systemctl daemon-reload
systemctl enable --now nginx-view
sleep 2
systemctl --no-pager --lines=15 status nginx-view || true

cat <<'EOF'

完成。打开 http://<服务器IP>:8000 进入控制台。
常用：
  journalctl -u nginx-view -f          看日志
  systemctl restart nginx-view         重启
  /etc/nginx-view/nginx-view.env       改参数
EOF
