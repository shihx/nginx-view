"""SQLite 持久化。全部同步实现，调用方用 asyncio.to_thread 隔离，避免阻塞事件循环。"""

from __future__ import annotations

import json
import sqlite3
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .config import ConfigError, Options, Route, Site, Snapshot, Upstream, options_to_dict, parse_options

SCHEMA = """
CREATE TABLE IF NOT EXISTS sites (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    name       TEXT    NOT NULL UNIQUE,
    hosts      TEXT    NOT NULL,
    listen     TEXT    NOT NULL,
    tls        INTEGER NOT NULL DEFAULT 0,
    enabled    INTEGER NOT NULL DEFAULT 1,
    kind       TEXT    NOT NULL DEFAULT 'http',
    options    TEXT    NOT NULL DEFAULT '{}',
    created_at TEXT    NOT NULL
);

CREATE TABLE IF NOT EXISTS routes (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    site_id      INTEGER NOT NULL REFERENCES sites(id) ON DELETE CASCADE,
    path_prefix  TEXT    NOT NULL DEFAULT '/',
    strip_prefix INTEGER NOT NULL DEFAULT 0,
    upstreams    TEXT    NOT NULL,
    sort         INTEGER NOT NULL DEFAULT 0,
    strategy     TEXT    NOT NULL DEFAULT 'round_robin',
    health_path  TEXT,
    max_fails    INTEGER NOT NULL DEFAULT 3,
    fail_timeout INTEGER NOT NULL DEFAULT 10
);

CREATE INDEX IF NOT EXISTS idx_routes_site ON routes(site_id);

CREATE TABLE IF NOT EXISTS certs (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    domain     TEXT    NOT NULL,
    domains    TEXT    NOT NULL,
    cert_path  TEXT    NOT NULL,
    key_path   TEXT    NOT NULL,
    not_after  TEXT,
    created_at TEXT    NOT NULL
);

CREATE TABLE IF NOT EXISTS access_logs (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    ts          TEXT    NOT NULL,
    host        TEXT,
    method      TEXT,
    path        TEXT,
    status      INTEGER,
    duration_ms REAL,
    size        INTEGER,
    upstream    TEXT,
    client_ip   TEXT,
    route       TEXT,
    ua          TEXT
);

CREATE INDEX IF NOT EXISTS idx_logs_ts ON access_logs(ts);

CREATE TABLE IF NOT EXISTS settings (
    k TEXT PRIMARY KEY,
    v TEXT NOT NULL
);
"""

# 老库升级用：表名 -> [(列名, 建列语句)]
MIGRATIONS = {
    "routes": (
        ("strategy", "TEXT NOT NULL DEFAULT 'round_robin'"),
        ("health_path", "TEXT"),
        ("max_fails", "INTEGER NOT NULL DEFAULT 3"),
        ("fail_timeout", "INTEGER NOT NULL DEFAULT 10"),
    ),
    "sites": (
        ("kind", "TEXT NOT NULL DEFAULT 'http'"),
        ("options", "TEXT NOT NULL DEFAULT '{}'"),
    ),
}

ROUTE_FIELDS = (
    "path_prefix",
    "strip_prefix",
    "upstreams",
    "sort",
    "strategy",
    "health_path",
    "max_fails",
    "fail_timeout",
)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _to_local(ts: str | None) -> str | None:
    """库里存的是 UTC（可能带也可能不带 tz），展示前换成服务器本地时区。"""
    if not ts:
        return None
    try:
        dt = datetime.fromisoformat(ts)
    except ValueError:
        return ts
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone().isoformat(timespec="seconds")


def _row_options(row: sqlite3.Row) -> Options:
    try:
        raw = json.loads(row["options"] or "{}")
    except (json.JSONDecodeError, IndexError, TypeError):
        raw = {}
    try:
        return parse_options(row["kind"] or "http", raw)
    except ConfigError:
        return Options()


class Store:
    def __init__(self, path: str | Path) -> None:
        p = str(path)
        self.path = p
        if p != ":memory:":
            Path(p).parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(p, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA foreign_keys=ON")
        self._conn.executescript(SCHEMA)
        self._migrate()
        self._conn.commit()
        self._lock = threading.RLock()
        self._version = 0

    def _migrate(self) -> None:
        for table, migrations in MIGRATIONS.items():
            cols = {r["name"] for r in self._conn.execute(f"PRAGMA table_info({table})")}
            for name, ddl in migrations:
                if name not in cols:
                    self._conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {ddl}")

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    # ---------- 读取 ----------

    def list_sites(self) -> list[dict]:
        with self._lock:
            rows = self._conn.execute("SELECT * FROM sites ORDER BY id").fetchall()
            return [self._site_dict(r) for r in rows]

    def get_site(self, site_id: int) -> dict | None:
        with self._lock:
            row = self._conn.execute("SELECT * FROM sites WHERE id=?", (site_id,)).fetchone()
            return self._site_dict(row) if row else None

    def snapshot(self) -> Snapshot:
        with self._lock:
            sites: list[Site] = []
            for row in self._conn.execute("SELECT * FROM sites WHERE enabled=1 ORDER BY id"):
                routes: list[Route] = []
                for r in self._conn.execute(
                    "SELECT * FROM routes WHERE site_id=? ORDER BY sort, id", (row["id"],)
                ):
                    routes.append(
                        Route(
                            path_prefix=r["path_prefix"],
                            strip_prefix=bool(r["strip_prefix"]),
                            strategy=r["strategy"] or "round_robin",
                            health_path=r["health_path"],
                            max_fails=int(r["max_fails"]),
                            fail_timeout=int(r["fail_timeout"]),
                            upstreams=tuple(
                                Upstream(url=u["url"], weight=int(u.get("weight", 1)))
                                for u in json.loads(r["upstreams"])
                            ),
                        )
                    )
                sites.append(
                    Site(
                        hosts=tuple(json.loads(row["hosts"])),
                        listen=tuple(int(p) for p in json.loads(row["listen"])),
                        tls=bool(row["tls"]),
                        kind=row["kind"] or "http",
                        options=_row_options(row),
                        routes=tuple(routes),
                    )
                )
            return Snapshot(sites=tuple(sites), version=self._version)

    # ---------- 站点写入 ----------

    def create_site(self, data: dict) -> dict:
        with self._lock:
            cur = self._conn.execute(
                "INSERT INTO sites(name, hosts, listen, tls, enabled, kind, options, created_at) "
                "VALUES(?,?,?,?,?,?,?,?)",
                (
                    data["name"],
                    json.dumps(data.get("hosts") or ["*"]),
                    json.dumps(data.get("listen") or [80]),
                    int(bool(data.get("tls", False))),
                    int(bool(data.get("enabled", True))),
                    data.get("kind") or "http",
                    json.dumps(data.get("options") or {}),
                    _now(),
                ),
            )
            self._conn.commit()
            self._version += 1
            return self._site_dict(
                self._conn.execute("SELECT * FROM sites WHERE id=?", (cur.lastrowid,)).fetchone()
            )

    def update_site(self, site_id: int, data: dict) -> dict | None:
        fields, values = [], []
        for key in ("name", "hosts", "listen"):
            if key in data and data[key] is not None:
                fields.append(f"{key}=?")
                values.append(json.dumps(data[key]))
        for key in ("tls", "enabled"):
            if key in data and data[key] is not None:
                fields.append(f"{key}=?")
                values.append(int(bool(data[key])))
        if "kind" in data and data["kind"]:
            fields.append("kind=?")
            values.append(data["kind"])
        if "options" in data and data["options"] is not None:
            fields.append("options=?")
            values.append(json.dumps(data["options"]))
        if not fields:
            return self.get_site(site_id)
        with self._lock:
            values.append(site_id)
            cur = self._conn.execute(f"UPDATE sites SET {', '.join(fields)} WHERE id=?", values)
            self._conn.commit()
            if cur.rowcount == 0:
                return None
            self._version += 1
            return self._site_dict(
                self._conn.execute("SELECT * FROM sites WHERE id=?", (site_id,)).fetchone()
            )

    def delete_site(self, site_id: int) -> bool:
        with self._lock:
            cur = self._conn.execute("DELETE FROM sites WHERE id=?", (site_id,))
            self._conn.commit()
            if cur.rowcount:
                self._version += 1
            return bool(cur.rowcount)

    # ---------- 路由写入 ----------

    def create_route(self, site_id: int, data: dict) -> dict | None:
        with self._lock:
            if not self._conn.execute("SELECT 1 FROM sites WHERE id=?", (site_id,)).fetchone():
                return None
            cur = self._conn.execute(
                "INSERT INTO routes(site_id, path_prefix, strip_prefix, upstreams, sort, "
                "strategy, health_path, max_fails, fail_timeout) VALUES(?,?,?,?,?,?,?,?,?)",
                (
                    site_id,
                    data.get("path_prefix") or "/",
                    int(bool(data.get("strip_prefix", False))),
                    json.dumps(data["upstreams"]),
                    int(data.get("sort", 0)),
                    data.get("strategy") or "round_robin",
                    data.get("health_path"),
                    int(data.get("max_fails", 3)),
                    int(data.get("fail_timeout", 10)),
                ),
            )
            self._conn.commit()
            self._version += 1
            return self._route_dict(
                self._conn.execute("SELECT * FROM routes WHERE id=?", (cur.lastrowid,)).fetchone()
            )

    def update_route(self, route_id: int, data: dict) -> dict | None:
        fields, values = [], []
        for key in ROUTE_FIELDS:
            if key in data and data[key] is not None:
                value = data[key]
                if key == "strip_prefix":
                    value = int(bool(value))
                elif key == "upstreams":
                    value = json.dumps(value)
                elif key in ("sort", "max_fails", "fail_timeout"):
                    value = int(value)
                fields.append(f"{key}=?")
                values.append(value)
        if not fields:
            return None
        with self._lock:
            values.append(route_id)
            cur = self._conn.execute(f"UPDATE routes SET {', '.join(fields)} WHERE id=?", values)
            self._conn.commit()
            if cur.rowcount == 0:
                return None
            self._version += 1
            return self._route_dict(
                self._conn.execute("SELECT * FROM routes WHERE id=?", (route_id,)).fetchone()
            )

    def delete_route(self, route_id: int) -> bool:
        with self._lock:
            cur = self._conn.execute("DELETE FROM routes WHERE id=?", (route_id,))
            self._conn.commit()
            if cur.rowcount:
                self._version += 1
            return bool(cur.rowcount)

    # ---------- 证书 ----------

    def list_certs(self) -> list[dict]:
        with self._lock:
            rows = self._conn.execute("SELECT * FROM certs ORDER BY id").fetchall()
            return [self._cert_dict(r) for r in rows]

    def get_cert(self, cert_id: int) -> dict | None:
        with self._lock:
            row = self._conn.execute("SELECT * FROM certs WHERE id=?", (cert_id,)).fetchone()
            return self._cert_dict(row) if row else None

    def create_cert(self, data: dict) -> dict:
        with self._lock:
            cur = self._conn.execute(
                "INSERT INTO certs(domain, domains, cert_path, key_path, not_after, created_at) "
                "VALUES(?,?,?,?,?,?)",
                (
                    data["domain"],
                    json.dumps(data["domains"]),
                    str(data["cert_path"]),
                    str(data["key_path"]),
                    data.get("not_after"),
                    _now(),
                ),
            )
            self._conn.commit()
            self._version += 1
            return self._cert_dict(
                self._conn.execute("SELECT * FROM certs WHERE id=?", (cur.lastrowid,)).fetchone()
            )

    def delete_cert(self, cert_id: int) -> dict | None:
        with self._lock:
            row = self._conn.execute("SELECT * FROM certs WHERE id=?", (cert_id,)).fetchone()
            if row is None:
                return None
            self._conn.execute("DELETE FROM certs WHERE id=?", (cert_id,))
            self._conn.commit()
            self._version += 1
            return self._cert_dict(row)

    # ---------- 访问日志 ----------

    def insert_logs(self, records: list) -> int:
        if not records:
            return 0
        rows = [
            (
                datetime.fromtimestamp(r.ts, tz=timezone.utc).isoformat(timespec="milliseconds"),
                r.host,
                r.method,
                r.path,
                r.status,
                round(r.duration_ms, 2),
                r.size,
                r.upstream,
                r.client_ip,
                r.route,
                r.ua,
            )
            for r in records
        ]
        with self._lock:
            self._conn.executemany(
                "INSERT INTO access_logs(ts, host, method, path, status, duration_ms, size, "
                "upstream, client_ip, route, ua) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                rows,
            )
            self._conn.commit()
        return len(rows)

    def query_logs(
        self,
        limit: int = 100,
        offset: int = 0,
        status: str | None = None,
        host: str | None = None,
        path: str | None = None,
        upstream: str | None = None,
        min_ms: float | None = None,
    ) -> list[dict]:
        where, values = [], []
        if status:
            if status.endswith("xx") and status[:-2].isdigit():
                base = int(status[0]) * 100
                where.append("status >= ? AND status < ?")
                values += [base, base + 100]
            elif status.isdigit():
                where.append("status = ?")
                values.append(int(status))
        if host:
            where.append("host = ?")
            values.append(host)
        if path:
            where.append("path LIKE ?")
            values.append(f"%{path}%")
        if upstream:
            where.append("upstream = ?")
            values.append(upstream)
        if min_ms is not None:
            where.append("duration_ms >= ?")
            values.append(min_ms)
        sql = "SELECT * FROM access_logs"
        if where:
            sql += " WHERE " + " AND ".join(where)
        sql += " ORDER BY id DESC LIMIT ? OFFSET ?"
        values += [limit, offset]
        with self._lock:
            return [dict(r) for r in self._conn.execute(sql, values)]

    def purge_logs(self, retain_days: int) -> int:
        cutoff = (datetime.now(timezone.utc) - timedelta(days=retain_days)).isoformat(
            timespec="milliseconds"
        )
        with self._lock:
            cur = self._conn.execute("DELETE FROM access_logs WHERE ts < ?", (cutoff,))
            self._conn.commit()
            return cur.rowcount or 0

    # ---------- 设置 ----------

    DEFAULTS = {
        # 访问日志
        "log_enabled": True,
        "log_sample": 1.0,
        "retain_days": 7,
        "log_batch": 200,
        "log_flush_ms": 1000,
        # 健康检查
        "health_enabled": True,
        "health_interval": 5.0,
        "probe_timeout": 3.0,
        # 新站点默认参数
        "default_client_max_body_size": 0,
        "default_connect_timeout": 5.0,
        "default_read_timeout": 60.0,
        "default_access_log": True,
        # 控制台会话
        "session_hours": 12,
    }

    def log_stats(self) -> dict:
        """日志表规模与时间跨度，概览页用。时间统一换成服务器本地时区。"""
        with self._lock:
            row = self._conn.execute(
                "SELECT COUNT(*) AS n, MIN(ts) AS oldest, MAX(ts) AS newest FROM access_logs"
            ).fetchone()
        size = 0
        if self.path != ":memory:":
            for suffix in ("", "-wal"):
                try:
                    size += Path(self.path + suffix).stat().st_size
                except OSError:
                    pass
        return {
            "rows": row["n"] or 0,
            "oldest": _to_local(row["oldest"]),
            "newest": _to_local(row["newest"]),
            "db_bytes": size,
        }

    def load_settings(self) -> dict:
        with self._lock:
            row = self._conn.execute("SELECT v FROM settings WHERE k='app'").fetchone()
        data = dict(self.DEFAULTS)
        if row:
            try:
                data.update(json.loads(row["v"]))
            except json.JSONDecodeError:
                pass
        return data

    def save_settings(self, data: dict) -> dict:
        merged = {**self.load_settings(), **{k: v for k, v in data.items() if v is not None}}
        with self._lock:
            self._conn.execute(
                "INSERT INTO settings(k, v) VALUES('app', ?) "
                "ON CONFLICT(k) DO UPDATE SET v=excluded.v",
                (json.dumps(merged),),
            )
            self._conn.commit()
        return merged

    # ---------- 控制台账号 ----------
    # 单独一个 settings 键，避免混进 /api/settings 一起吐出去

    def get_auth(self) -> dict | None:
        with self._lock:
            row = self._conn.execute("SELECT v FROM settings WHERE k='auth'").fetchone()
        if not row:
            return None
        try:
            return json.loads(row["v"])
        except (json.JSONDecodeError, TypeError):
            return None

    def save_auth(self, data: dict) -> None:
        with self._lock:
            self._conn.execute(
                "INSERT INTO settings(k, v) VALUES('auth', ?) "
                "ON CONFLICT(k) DO UPDATE SET v=excluded.v",
                (json.dumps(data),),
            )
            self._conn.commit()

    # ---------- 内部 ----------

    @staticmethod
    def _cert_dict(row: sqlite3.Row) -> dict:
        return {
            "id": row["id"],
            "domain": row["domain"],
            "domains": json.loads(row["domains"]),
            "cert_path": row["cert_path"],
            "key_path": row["key_path"],
            "not_after": row["not_after"],
            "created_at": row["created_at"],
        }

    def _site_dict(self, row: sqlite3.Row) -> dict:
        return {
            "id": row["id"],
            "name": row["name"],
            "hosts": json.loads(row["hosts"]),
            "listen": json.loads(row["listen"]),
            "tls": bool(row["tls"]),
            "enabled": bool(row["enabled"]),
            "kind": row["kind"] or "http",
            "options": options_to_dict(_row_options(row)),
            "created_at": row["created_at"],
            "routes": [
                self._route_dict(r)
                for r in self._conn.execute(
                    "SELECT * FROM routes WHERE site_id=? ORDER BY sort, id", (row["id"],)
                )
            ],
        }

    @staticmethod
    def _route_dict(row: sqlite3.Row) -> dict:
        return {
            "id": row["id"],
            "site_id": row["site_id"],
            "path_prefix": row["path_prefix"],
            "strip_prefix": bool(row["strip_prefix"]),
            "upstreams": json.loads(row["upstreams"]),
            "sort": row["sort"],
            "strategy": row["strategy"],
            "health_path": row["health_path"],
            "max_fails": row["max_fails"],
            "fail_timeout": row["fail_timeout"],
        }
