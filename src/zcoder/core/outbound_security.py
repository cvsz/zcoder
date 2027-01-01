"""Security boundary for caller-supplied outbound HTTP(S) URLs.

This module is intentionally separate from ``resilience.safe_urlopen`` because
that helper is also used by explicitly local model gateways.  Callers handling
untrusted external URLs should use this stricter boundary instead.
"""

from __future__ import annotations

import http.client
import ipaddress
import socket
import ssl
import urllib.parse
import urllib.request
from typing import Any, cast

from zcoder.core.provider_policy import enforce_outbound_url_policy

_IPV6_GLOBAL_UNICAST = ipaddress.IPv6Network("2000::/3")
_IPV6_NAT64_WELL_KNOWN = ipaddress.IPv6Network("64:ff9b::/96")


def _require_global_address(address: str, *, hostname: str) -> None:
    ip = ipaddress.ip_address(address)
    if isinstance(ip, ipaddress.IPv6Address):
        embedded_addresses = [ip.ipv4_mapped, ip.sixtofour]
        if ip in _IPV6_NAT64_WELL_KNOWN:
            embedded_addresses.append(ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF))
        if ip.teredo is not None:
            embedded_addresses.extend(ip.teredo)
        for embedded in embedded_addresses:
            if embedded is not None:
                _require_global_address(str(embedded), hostname=hostname)
        # is_global alone can admit reserved IPv6 ranges, including obsolete
        # IPv4-compatible addresses. Permit global-unicast space and only the
        # two explicit non-global-prefix representations checked above.
        # The well-known NAT64 prefix is itself marked reserved by ipaddress.
        if (
            ip.ipv4_mapped is None
            and ip not in _IPV6_NAT64_WELL_KNOWN
            and (ip not in _IPV6_GLOBAL_UNICAST or ip.is_reserved)
        ):
            raise ValueError(f"Outbound URL host '{hostname}' resolves to a non-public address")
    # is_global also includes multicast and legacy IPv6 site-local addresses.
    # Outbound HTTP connections must only be made to public unicast addresses.
    if not ip.is_global or ip.is_multicast or (isinstance(ip, ipaddress.IPv6Address) and ip.is_site_local):
        raise ValueError(f"Outbound URL host '{hostname}' resolves to a non-public address")


def _resolve_public_addresses(url: str) -> tuple[str, ...]:
    """ตรวจ URL และคืน IP สาธารณะที่จะใช้เชื่อมต่อจริง"""

    parsed = urllib.parse.urlsplit(url)
    scheme = parsed.scheme.lower()
    if scheme not in {"http", "https"}:
        raise ValueError(f"Unsupported URL scheme for external request: {parsed.scheme or '<missing>'}")
    if not parsed.hostname:
        raise ValueError("External URL must include a hostname")
    if parsed.username is not None or parsed.password is not None:
        raise ValueError("External URL must not contain userinfo")

    hostname = parsed.hostname.rstrip(".")
    if not hostname:
        raise ValueError("External URL must include a hostname")

    try:
        literal = ipaddress.ip_address(hostname)
    except ValueError:
        literal = None

    if literal is not None:
        _require_global_address(str(literal), hostname=hostname)
        return (str(literal),)

    port = parsed.port or (443 if scheme == "https" else 80)
    try:
        answers = socket.getaddrinfo(hostname, port, type=socket.SOCK_STREAM)
    except socket.gaierror as exc:
        raise ValueError(f"External URL hostname could not be resolved: {hostname}") from exc
    if not answers:
        raise ValueError(f"External URL hostname could not be resolved: {hostname}")

    resolved = tuple(dict.fromkeys(str(answer[4][0]) for answer in answers if answer[4]))
    if not resolved:
        raise ValueError(f"External URL hostname could not be resolved: {hostname}")
    for address in resolved:
        _require_global_address(address, hostname=hostname)
    return resolved


def validate_external_http_url(url: str) -> None:
    """ปฏิเสธ URL หาก resolve ไปยัง IP ที่ไม่ใช่ public ทั้งหมด

    ปฏิเสธ userinfo เพื่อป้องกัน URL กำกวม เช่น
    ``public.example@127.0.0.1``.
    """

    _resolve_public_addresses(url)


def _connect_to_validated_address(
    addresses: tuple[str, ...],
    *,
    port: int,
    timeout: float | None,
    source_address: tuple[str, int] | None,
) -> socket.socket:
    last_error: OSError | None = None
    for address in addresses:
        try:
            return socket.create_connection((address, port), timeout, source_address)
        except OSError as exc:
            last_error = exc
    if last_error is not None:
        raise last_error
    raise OSError("External URL has no validated address")


class _PinnedHTTPConnection(http.client.HTTPConnection):
    def __init__(self, host: str, *, addresses: tuple[str, ...], **kwargs: Any) -> None:
        self._validated_addresses = addresses
        self._source_address: Any = kwargs.get("source_address")
        super().__init__(host, **kwargs)

    def connect(self) -> None:
        self.sock = _connect_to_validated_address(
            self._validated_addresses,
            port=self.port,
            timeout=self.timeout,
            source_address=self._source_address,
        )


class _PinnedHTTPSConnection(http.client.HTTPSConnection):
    def __init__(
        self,
        host: str,
        *,
        addresses: tuple[str, ...],
        server_hostname: str,
        **kwargs: Any,
    ) -> None:
        self._validated_addresses = addresses
        self._server_hostname = server_hostname
        self._source_address: Any = kwargs.get("source_address")
        tls_context = kwargs.get("context")
        if tls_context is None:
            tls_context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
            tls_context.load_default_certs()
            tls_context.minimum_version = ssl.TLSVersion.TLSv1_2
        elif isinstance(tls_context, ssl.SSLContext):
            if tls_context.minimum_version < ssl.TLSVersion.TLSv1_2:
                tls_context.minimum_version = ssl.TLSVersion.TLSv1_2
            tls_context.verify_mode = ssl.CERT_REQUIRED
            tls_context.check_hostname = True
        self._tls_context: Any = tls_context
        super().__init__(host, **kwargs)

    def connect(self) -> None:
        if getattr(self, "_tunnel_host", None):
            raise OSError("External HTTPS proxy tunneling is disabled")
        raw_socket = _connect_to_validated_address(
            self._validated_addresses,
            port=self.port,
            timeout=self.timeout,
            source_address=self._source_address,
        )
        try:
            self.sock = self._tls_context.wrap_socket(raw_socket, server_hostname=self._server_hostname)
        except Exception:
            raw_socket.close()
            raise


class _PinnedHTTPHandler(urllib.request.HTTPHandler):
    def http_open(self, req):
        enforce_outbound_url_policy(req.full_url)
        addresses = _resolve_public_addresses(req.full_url)

        def connection_factory(host: str, **kwargs: Any) -> _PinnedHTTPConnection:
            return _PinnedHTTPConnection(host, addresses=addresses, **kwargs)

        return self.do_open(cast(Any, connection_factory), req)


class _PinnedHTTPSHandler(urllib.request.HTTPSHandler):
    def https_open(self, req):
        enforce_outbound_url_policy(req.full_url)
        addresses = _resolve_public_addresses(req.full_url)
        server_hostname = urllib.parse.urlsplit(req.full_url).hostname or ""

        def connection_factory(host: str, **kwargs: Any) -> _PinnedHTTPSConnection:
            return _PinnedHTTPSConnection(
                host,
                addresses=addresses,
                server_hostname=server_hostname,
                **kwargs,
            )

        return self.do_open(
            cast(Any, connection_factory),
            req,
            context=self._context,
            check_hostname=self._check_hostname,
        )


class _ExternalRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Re-validate every redirect target before urllib follows it."""

    max_repeats = 3
    max_redirections = 5

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        enforce_outbound_url_policy(newurl)
        validate_external_http_url(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def safe_external_urlopen(req: urllib.request.Request, timeout: float):
    """เปิด URL ภายนอกที่ผู้เรียกส่งมา โดยตรวจ SSRF ก่อนเชื่อมต่อ

    ตรวจ URL เริ่มต้นและ redirect ปิดการค้นหา proxy จาก environment และ pin
    DNS answer ที่ผ่าน validation เข้ากับ socket เพื่อป้องกัน DNS rebinding
    production ควรบังคับ egress policy ที่ network boundary เพิ่มเติมด้วย
    """

    enforce_outbound_url_policy(req.full_url)
    validate_external_http_url(req.full_url)
    opener = urllib.request.build_opener(
        urllib.request.ProxyHandler({}),
        _ExternalRedirectHandler(),
        _PinnedHTTPHandler(),
        _PinnedHTTPSHandler(),
    )
    return opener.open(req, timeout=timeout)
