"""证书管理：上传校验、SNI 动态选证、自签兜底。路径全部用 pathlib，Windows/Linux 通用。"""

from __future__ import annotations

import datetime as dt
import logging
import os
import re
import ssl
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID

log = logging.getLogger("nginxview.certs")
UTC = dt.timezone.utc
SAFE = re.compile(r"[^a-z0-9._-]+")


def secure_file(path: Path) -> None:
    """POSIX 收紧私钥权限；Windows 依赖 ACL，不做额外处理。"""
    if os.name == "posix":
        try:
            os.chmod(path, 0o600)
        except OSError:
            log.warning("无法设置文件权限: %s", path)


def safe_name(domain: str) -> str:
    name = SAFE.sub("_", domain.lower().replace("*", "wildcard"))
    return name.strip("_") or "cert"


def cert_domains(cert: x509.Certificate) -> list[str]:
    try:
        san = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
        names = list(san.get_values_for_type(x509.DNSName))
    except x509.ExtensionNotFound:
        names = []
    if not names:
        names = [a.value for a in cert.subject.get_attributes_for_oid(NameOID.COMMON_NAME)]
    return sorted({n.lower() for n in names if n})


def cert_not_after(cert: x509.Certificate) -> dt.datetime:
    v = getattr(cert, "not_valid_after_utc", None)
    return v or cert.not_valid_after.replace(tzinfo=UTC)


def validate_pair(cert_pem: bytes, key_pem: bytes) -> dict:
    """校验证书与私钥是否配对，返回域名与到期时间。"""
    try:
        cert = x509.load_pem_x509_certificate(cert_pem)
    except Exception as exc:
        raise ValueError(f"证书不是合法 PEM: {exc}") from exc
    try:
        key = serialization.load_pem_private_key(key_pem, password=None)
    except Exception as exc:
        raise ValueError(f"私钥不是合法 PEM（不支持带密码的私钥）: {exc}") from exc

    if cert.public_key().public_numbers() != key.public_key().public_numbers():
        raise ValueError("证书与私钥不匹配")

    domains = cert_domains(cert)
    if not domains:
        raise ValueError("证书里找不到域名（SAN / CN 均为空）")
    not_after = cert_not_after(cert)
    if not_after < dt.datetime.now(UTC):
        raise ValueError(f"证书已过期: {not_after.isoformat()}")
    return {"domains": domains, "not_after": not_after.isoformat(timespec="seconds")}


def generate_self_signed(cert_path: Path, key_path: Path, common_name: str, days: int = 365) -> None:
    """生成自签证书，仅用于没有配置任何证书时的兜底握手。"""
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, common_name)])
    now = dt.datetime.now(UTC)
    if re.fullmatch(r"[0-9.]+", common_name):
        alt = [x509.IPAddress(__import__("ipaddress").ip_address(common_name))]
    else:
        alt = [x509.DNSName(common_name)]
    cert = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - dt.timedelta(days=1))
        .not_valid_after(now + dt.timedelta(days=days))
        .add_extension(x509.SubjectAlternativeName(alt), critical=False)
        .sign(key, hashes.SHA256())
    )
    cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    key_path.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    secure_file(key_path)


def build_context(cert_path: Path, key_path: Path) -> ssl.SSLContext:
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    ctx.load_cert_chain(certfile=str(cert_path), keyfile=str(key_path))
    return ctx


class CertManager:
    """一个监听端口服务所有域名：默认证书兜底，SNI 回调时按域名换 context。"""

    def __init__(self, cert_dir: str | Path) -> None:
        self.dir = Path(cert_dir)
        self.dir.mkdir(parents=True, exist_ok=True)
        self._by_domain: dict[str, ssl.SSLContext] = {}
        self._server: ssl.SSLContext | None = None
        self._default_paths: tuple[Path, Path] | None = None
        self._generation = 0

    @property
    def generation(self) -> int:
        return self._generation

    @property
    def domains(self) -> list[str]:
        return sorted(self._by_domain)

    @property
    def server_context(self) -> ssl.SSLContext:
        if self._server is None:
            self.load([])
        assert self._server is not None
        return self._server

    # ---------- 装填 ----------

    def load(self, rows: list[dict]) -> None:
        by_domain: dict[str, ssl.SSLContext] = {}
        default_paths: tuple[Path, Path] | None = None

        for row in rows:
            cert_path, key_path = Path(row["cert_path"]), Path(row["key_path"])
            if not (cert_path.exists() and key_path.exists()):
                log.warning("证书文件缺失: %s", cert_path)
                continue
            try:
                ctx = build_context(cert_path, key_path)
            except Exception:
                log.exception("证书加载失败: %s", cert_path)
                continue
            for name in row.get("domains") or [row["domain"]]:
                by_domain[name.lower()] = ctx
            if default_paths is None:
                default_paths = (cert_path, key_path)

        if default_paths is None:
            default_paths = self._ensure_fallback()

        changed = default_paths != self._default_paths
        self._by_domain = by_domain
        self._default_paths = default_paths
        if changed or self._server is None:
            self._server = self._make_server(*default_paths)
            self._generation += 1

    def _make_server(self, cert_path: Path, key_path: Path) -> ssl.SSLContext:
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.minimum_version = ssl.TLSVersion.TLSv1_2
        ctx.load_cert_chain(certfile=str(cert_path), keyfile=str(key_path))
        ctx.set_servername_callback(self.sni_callback)
        return ctx

    def _ensure_fallback(self) -> tuple[Path, Path]:
        cert_path = self.dir / "_selfsigned.crt"
        key_path = self.dir / "_selfsigned.key"
        if not (cert_path.exists() and key_path.exists()):
            generate_self_signed(cert_path, key_path, "localhost")
            log.info("已生成自签兜底证书: %s", cert_path)
        return cert_path, key_path

    # ---------- SNI ----------

    def lookup(self, server_name: str | None) -> ssl.SSLContext | None:
        if not server_name:
            return None
        name = server_name.lower().rstrip(".")
        hit = self._by_domain.get(name)
        if hit is not None:
            return hit
        parts = name.split(".")
        while len(parts) > 2:
            parts.pop(0)
            wildcard = self._by_domain.get("*." + ".".join(parts))
            if wildcard is not None:
                return wildcard
        return None

    def sni_callback(self, sslobj, server_name, ctx):
        target = self.lookup(server_name)
        if target is not None:
            sslobj.context = target
        return None

    # ---------- 落盘 ----------

    def store_pair(self, domain: str, cert_pem: str, key_pem: str) -> tuple[Path, Path]:
        base = safe_name(domain)
        cert_path = self.dir / f"{base}.crt"
        key_path = self.dir / f"{base}.key"
        cert_path.write_text(cert_pem, encoding="utf-8")
        key_path.write_text(key_pem, encoding="utf-8")
        secure_file(key_path)
        return cert_path, key_path
