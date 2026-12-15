"""重置控制台管理员密码（忘记密码时的救命通道）。

必须能在跑服务的那台机器上执行本脚本，等价于「有 root/shell 就能改密码」，
所以不需要原密码。

用法：
    python scripts/reset_password.py 新密码            # 重置 admin
    python scripts/reset_password.py 新密码 --user bob # 同时改用户名
    python scripts/reset_password.py --db D:\\data\\nginxview.db 新密码

重置后会 ver+1，所有已登录的浏览器/设备立刻掉线。
"""

from __future__ import annotations

import argparse
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from nginxview.auth import hash_password, password_problem  # noqa: E402
from nginxview.store import Store  # noqa: E402


def default_db() -> Path:
    home = os.environ.get("NGINXVIEW_HOME")
    if home:
        return Path(home) / "data" / "nginxview.db"
    return Path(__file__).resolve().parents[1] / "data" / "nginxview.db"


def main() -> int:
    ap = argparse.ArgumentParser(description="重置 nginx-view 控制台管理员密码")
    ap.add_argument("password", help="新密码（至少 8 位）")
    ap.add_argument("--user", help="同时把用户名改成这个（默认保持原用户名）")
    ap.add_argument("--db", help="SQLite 路径，默认 data/nginxview.db 或 $NGINXVIEW_HOME")
    args = ap.parse_args()

    problem = password_problem(args.password)
    if problem:
        print(f"[x] {problem}")
        return 1

    db = Path(args.db) if args.db else default_db()
    if not db.exists():
        print(f"[x] 找不到数据库 {db}；用 --db 指定，或先设 NGINXVIEW_HOME")
        return 1

    store = Store(db)
    try:
        rec = store.get_auth()
        if not rec:
            print("[x] 还没有管理员记录，直接打开控制台创建即可")
            return 1
        username = (args.user or rec.get("username") or "admin").strip() or "admin"
        updated = {
            **rec,
            **hash_password(args.password),
            "username": username,
            "ver": int(rec.get("ver", 1)) + 1,
            "updated_at": int(time.time()),
        }
        store.save_auth(updated)
        print(f"[ok] 已重置 {db}")
        print(f"     用户名 {username}，新密码 {args.password}，版本 {rec.get('ver', 1)} -> {updated['ver']}")
        print("     已登录的会话全部失效，重启服务后即可用新密码登录")
    finally:
        store.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
