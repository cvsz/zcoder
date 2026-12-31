"""Regression coverage for caller-supplied external URL SSRF guards."""

import socket

import pytest

from zcoder.core.outbound_security import validate_external_http_url


def test_external_url_rejects_loopback_ip_literal():
    with pytest.raises(ValueError, match="non-public"):
        validate_external_http_url("http://127.0.0.1:8080/internal")


def test_external_url_rejects_ipv6_loopback_literal():
    with pytest.raises(ValueError, match="non-public"):
        validate_external_http_url("http://[::1]/internal")


def test_external_url_rejects_private_dns_resolution(monkeypatch):
    def fake_getaddrinfo(host, port, *, type):
        assert host == "internal.example"
        assert type == socket.SOCK_STREAM
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("10.23.4.5", port))]

    monkeypatch.setattr(socket, "getaddrinfo", fake_getaddrinfo)

    with pytest.raises(ValueError, match="non-public"):
        validate_external_http_url("https://internal.example/data")


def test_external_url_rejects_mixed_public_and_private_dns(monkeypatch):
    def fake_getaddrinfo(host, port, *, type):
        assert type == socket.SOCK_STREAM
        return [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", port)),
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("192.168.1.9", port)),
        ]

    monkeypatch.setattr(socket, "getaddrinfo", fake_getaddrinfo)

    with pytest.raises(ValueError, match="non-public"):
        validate_external_http_url("https://mixed.example/data")


def test_external_url_accepts_exclusively_public_dns(monkeypatch):
    def fake_getaddrinfo(host, port, *, type):
        assert host == "public.example"
        assert type == socket.SOCK_STREAM
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", port))]

    monkeypatch.setattr(socket, "getaddrinfo", fake_getaddrinfo)

    assert validate_external_http_url("https://public.example/data") is None


def test_external_url_rejects_userinfo_hostname_confusion():
    with pytest.raises(ValueError, match="userinfo"):
        validate_external_http_url("https://public.example@127.0.0.1/internal")


@pytest.mark.parametrize(
    "url",
    [
        "http://[64:ff9b::a00:1]/internal",
        "http://[2002:0a00:0001::1]/internal",
    ],
)
def test_external_url_rejects_non_public_transition_ipv6(url):
    with pytest.raises(ValueError, match="non-public"):
        validate_external_http_url(url)


@pytest.mark.parametrize(
    "url",
    [
        "http://224.0.0.1/model.gguf",
        "http://[ff02::1]/model.gguf",
        "http://[ff0e::1]/model.gguf",
        "http://[fec0::1]/model.gguf",
    ],
)
def test_external_url_rejects_multicast_and_legacy_site_local_literals(url):
    with pytest.raises(ValueError, match="non-public"):
        validate_external_http_url(url)


@pytest.mark.parametrize(
    ("family", "address"),
    [(socket.AF_INET, "224.0.0.1"), (socket.AF_INET6, "fec0::1")],
)
def test_external_url_rejects_mixed_public_and_non_unicast_dns(monkeypatch, family, address):
    def fake_getaddrinfo(host, port, *, type):
        return [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", port)),
            (family, socket.SOCK_STREAM, 6, "", (address, port)),
        ]

    monkeypatch.setattr(socket, "getaddrinfo", fake_getaddrinfo)

    with pytest.raises(ValueError, match="non-public"):
        validate_external_http_url("https://mixed.example/model.gguf")


@pytest.mark.parametrize(
    "address",
    ["::93.184.216.34", "4000::1", "8000::1", "64:ff9b:1::5db8:d822"],
)
def test_external_url_rejects_reserved_ipv6(address):
    with pytest.raises(ValueError, match="non-public"):
        validate_external_http_url(f"http://[{address}]/data")


@pytest.mark.parametrize(
    "address",
    ["2001:4860::1", "::ffff:93.184.216.34", "64:ff9b::5db8:d822"],
)
def test_external_url_accepts_explicit_public_ipv6(address):
    assert validate_external_http_url(f"http://[{address}]/data") is None
