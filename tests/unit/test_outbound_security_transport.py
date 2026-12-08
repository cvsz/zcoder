"""Transport-level regression guards for external outbound URL security."""

from __future__ import annotations

import urllib.request

import zcoder.core.outbound_security as outbound_security


def test_external_urlopen_disables_environment_proxies(monkeypatch) -> None:
    captured_handlers: list[object] = []

    class FakeOpener:
        def open(self, req, timeout):
            assert req.full_url == "https://public.example/data"
            assert timeout == 3
            return object()

    def fake_build_opener(*handlers):
        captured_handlers.extend(handlers)
        return FakeOpener()

    monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:8888")
    monkeypatch.setattr(outbound_security, "validate_external_http_url", lambda _url: None)
    monkeypatch.setattr(urllib.request, "build_opener", fake_build_opener)

    req = urllib.request.Request("https://public.example/data")
    outbound_security.safe_external_urlopen(req, timeout=3)

    proxy_handlers = [h for h in captured_handlers if isinstance(h, urllib.request.ProxyHandler)]
    assert len(proxy_handlers) == 1
    assert proxy_handlers[0].proxies == {}


def test_external_redirect_revalidates_destination() -> None:
    handler = outbound_security._ExternalRedirectHandler()
    req = urllib.request.Request("https://public.example/start")

    try:
        handler.redirect_request(
            req,
            fp=None,
            code=302,
            msg="Found",
            headers={},
            newurl="http://127.0.0.1/internal",
        )
    except ValueError as exc:
        assert "non-public" in str(exc)
    else:
        raise AssertionError("private redirect target was not rejected")


def test_external_url_rejects_ipv4_mapped_ipv6_loopback() -> None:
    try:
        outbound_security.validate_external_http_url("http://[::ffff:127.0.0.1]/internal")
    except ValueError as exc:
        assert "non-public" in str(exc)
    else:
        raise AssertionError("IPv4-mapped IPv6 loopback was not rejected")


def test_pinned_http_connection_uses_the_validated_address(monkeypatch) -> None:
    connected_to = []
    expected_socket = object()

    def fake_create_connection(address, timeout, source_address):
        connected_to.append((address, timeout, source_address))
        return expected_socket

    monkeypatch.setattr(outbound_security.socket, "create_connection", fake_create_connection)
    connection = outbound_security._PinnedHTTPConnection(
        "public.example", addresses=("93.184.216.34",), timeout=3
    )

    connection.connect()

    assert connected_to == [(("93.184.216.34", 80), 3, None)]
    assert connection.sock is expected_socket


def test_pinned_https_connection_preserves_tls_hostname(monkeypatch) -> None:
    connected_to = []
    wrapped = []
    raw_socket = object()
    tls_socket = object()

    class FakeContext:
        def wrap_socket(self, sock, *, server_hostname):
            wrapped.append((sock, server_hostname))
            return tls_socket

    def fake_create_connection(address, timeout, source_address):
        connected_to.append(address)
        return raw_socket

    monkeypatch.setattr(outbound_security.socket, "create_connection", fake_create_connection)
    connection = outbound_security._PinnedHTTPSConnection(
        "public.example:443",
        addresses=("93.184.216.34",),
        server_hostname="public.example",
        timeout=3,
        context=FakeContext(),
    )

    connection.connect()

    assert connected_to == [("93.184.216.34", 443)]
    assert wrapped == [(raw_socket, "public.example")]
    assert connection.sock is tls_socket


def test_pinned_http_handler_resolves_once_for_the_actual_connection(monkeypatch) -> None:
    import socket

    def fake_getaddrinfo(host, port, *, type):
        assert host == "public.example"
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", port))]

    monkeypatch.setattr(outbound_security.socket, "getaddrinfo", fake_getaddrinfo)
    handler = outbound_security._PinnedHTTPHandler()
    opened = []

    def fake_do_open(connection_factory, req, **kwargs):
        connection = connection_factory("public.example:80", timeout=3)
        opened.append((req.full_url, connection._validated_addresses))
        return object()

    monkeypatch.setattr(handler, "do_open", fake_do_open)
    handler.http_open(urllib.request.Request("http://public.example/data"))

    assert opened == [("http://public.example/data", ("93.184.216.34",))]


def test_external_url_rejects_dns_rebinding_before_connect(monkeypatch) -> None:
    import socket

    lookups = 0
    connect_attempts = []

    def changing_getaddrinfo(host, port, *, type):
        nonlocal lookups
        lookups += 1
        address = "93.184.216.34" if lookups == 1 else "169.254.169.254"
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (address, port))]

    def unexpected_connect(address, timeout, source_address):
        connect_attempts.append(address)
        raise AssertionError("connection must not occur after a private DNS answer")

    monkeypatch.setattr(outbound_security.socket, "getaddrinfo", changing_getaddrinfo)
    monkeypatch.setattr(outbound_security.socket, "create_connection", unexpected_connect)

    req = urllib.request.Request("http://public.example/data")
    try:
        outbound_security.safe_external_urlopen(req, timeout=3)
    except ValueError as exc:
        assert "non-public" in str(exc)
    else:
        raise AssertionError("private rebinding answer was not rejected")

    assert lookups >= 2
    assert connect_attempts == []


def test_safe_external_urlopen_connects_to_pinned_ip(monkeypatch) -> None:
    import socket
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    from threading import Thread

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"pinned")

        def log_message(self, _format, *_args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    port = server.server_address[1]
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()

    original_getaddrinfo = socket.getaddrinfo
    original_create_connection = socket.create_connection
    connected_to = []

    def fake_getaddrinfo(host, requested_port, *args, **kwargs):
        if host == "public.example":
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", requested_port))]
        return original_getaddrinfo(host, requested_port, *args, **kwargs)

    def local_test_transport(address, timeout=None, source_address=None):
        connected_to.append(address)
        assert address == ("93.184.216.34", port)
        return original_create_connection(("127.0.0.1", port), timeout, source_address)

    monkeypatch.setattr(socket, "getaddrinfo", fake_getaddrinfo)
    monkeypatch.setattr(socket, "create_connection", local_test_transport)
    try:
        req = urllib.request.Request(f"http://public.example:{port}/payload")
        with outbound_security.safe_external_urlopen(req, timeout=3) as response:
            assert response.read() == b"pinned"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)

    assert connected_to == [("93.184.216.34", port)]
