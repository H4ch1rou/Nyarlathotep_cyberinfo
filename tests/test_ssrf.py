"""Protección SSRF del fetcher: allowlist, IPs privadas (antes y después de redirecciones),
esquemas/puertos y bloqueo en el momento de conectar (DNS rebinding)."""

import httpx
import pytest

from app.ingest.http import (
    BlockedURLError,
    FetchError,
    GuardedNetworkBackend,
    HostPolicy,
    SafeFetcher,
    is_public_ip,
    resolve_public,
)

PUBLIC_IP = "93.184.216.34"


def fake_resolver(mapping):
    def _resolve(host, port):
        ip = mapping.get(host, host if host.replace(".", "").isdigit() else PUBLIC_IP)
        if not is_public_ip(ip):
            raise BlockedURLError(f"SSRF: {host} resuelve a una IP no pública ({ip})")
        return ip

    return _resolve


def make_fetcher(handler, mapping=None, domains=("news.example.com",)):
    return SafeFetcher(
        HostPolicy.from_urls([f"https://{d}/" for d in domains]),
        transport=httpx.MockTransport(handler),
        resolver=fake_resolver(mapping or {}),
    )


@pytest.mark.parametrize(
    "ip",
    [
        "127.0.0.1",
        "10.0.0.5",
        "172.16.3.4",
        "192.168.1.1",
        "169.254.169.254",
        "0.0.0.0",
        "100.64.0.1",
        "::1",
        "fe80::1",
        "fc00::1",
        "::ffff:127.0.0.1",
        "224.0.0.1",
    ],
)
def test_non_public_ips(ip):
    assert not is_public_ip(ip)


def test_public_ip():
    assert is_public_ip(PUBLIC_IP)
    assert is_public_ip("2606:4700:4700::1111")


def test_literal_private_ip_url_blocked():
    with pytest.raises(BlockedURLError):
        resolve_public("127.0.0.1", 80)


def test_host_not_in_allowlist_blocked():
    fetcher = make_fetcher(lambda r: httpx.Response(200, text="ok"))
    with pytest.raises(BlockedURLError, match="no declarado"):
        fetcher.get("https://evil.example.net/feed")


def test_subdomain_of_declared_host_allowed():
    policy = HostPolicy.from_urls(["https://www.theregister.com/security/"])
    assert policy.allows("api.theregister.com")
    assert policy.allows("www.theregister.com")
    assert not policy.allows("theregister.com.evil.net")
    assert not policy.allows("eviltheregister.com")


@pytest.mark.parametrize(
    "url",
    [
        "file:///etc/passwd",
        "gopher://news.example.com/",
        "ftp://news.example.com/",
        "https://news.example.com:6379/",
        "https://user:pass@news.example.com/",
    ],
)
def test_bad_scheme_port_credentials_blocked(url):
    fetcher = make_fetcher(lambda r: httpx.Response(200, text="ok"))
    with pytest.raises(BlockedURLError):
        fetcher.get(url)


def test_declared_host_resolving_to_private_ip_blocked():
    fetcher = make_fetcher(
        lambda r: httpx.Response(200, text="ok"), {"news.example.com": "10.1.2.3"}
    )
    with pytest.raises(BlockedURLError, match="SSRF"):
        fetcher.get("https://news.example.com/feed")


def test_redirect_to_private_ip_blocked():
    def handler(request):
        if request.url.host == "news.example.com":
            return httpx.Response(302, headers={"Location": "http://169.254.169.254/latest/"})
        return httpx.Response(200, text="metadata!")

    fetcher = make_fetcher(handler, domains=("news.example.com", "169.254.169.254"))
    with pytest.raises(BlockedURLError):
        fetcher.get("https://news.example.com/feed")


def test_redirect_to_undeclared_host_blocked():
    def handler(request):
        return httpx.Response(302, headers={"Location": "https://internal.corp.example/"})

    fetcher = make_fetcher(handler)
    with pytest.raises(BlockedURLError, match="no declarado"):
        fetcher.get("https://news.example.com/feed")


def test_redirect_to_allowed_host_followed():
    def handler(request):
        if request.url.path == "/old":
            return httpx.Response(301, headers={"Location": "/new"})
        return httpx.Response(200, content=b"<rss/>")

    fetcher = make_fetcher(handler)
    res = fetcher.get("https://news.example.com/old")
    assert res.url == "https://news.example.com/new"
    assert res.content == b"<rss/>"


def test_redirect_loop_limited():
    fetcher = make_fetcher(lambda r: httpx.Response(302, headers={"Location": "/loop"}))
    with pytest.raises(FetchError, match="redirecciones"):
        fetcher.get("https://news.example.com/loop")


def test_response_size_limit():
    big = b"x" * (6 * 1024 * 1024)
    fetcher = make_fetcher(lambda r: httpx.Response(200, content=big))
    with pytest.raises(FetchError, match=r"grande|máximo"):
        fetcher.get("https://news.example.com/big")
    assert fetcher.get("https://news.example.com/big", max_bytes=7 * 1024 * 1024).content == big


def test_conditional_get_and_user_agent():
    seen = {}

    def handler(request):
        seen.update(request.headers)
        return httpx.Response(304)

    fetcher = make_fetcher(handler)
    res = fetcher.get("https://news.example.com/feed", etag='"abc"', last_modified="Wed")
    assert res.not_modified
    assert seen["if-none-match"] == '"abc"'
    assert seen["if-modified-since"] == "Wed"
    assert seen["user-agent"].startswith("Nyarlathotep_cyberinfo")
    assert "rss" in seen["accept"]


def test_network_backend_blocks_rebinding_at_connect_time():
    """Aunque la validación previa pasara, el backend vuelve a resolver al conectar."""
    calls = []

    def rebinding_resolver(host, port):
        calls.append(host)
        return resolve_public("127.0.0.1", port)  # siempre bloquea

    backend = GuardedNetworkBackend(rebinding_resolver)
    with pytest.raises(BlockedURLError):
        backend.connect_tcp("rebind.example.com", 443)
    assert calls == ["rebind.example.com"]


def test_real_transport_uses_guarded_backend():
    fetcher = SafeFetcher(HostPolicy.from_urls(["https://localhost/"]))
    # 'localhost' está declarado, pero resuelve a loopback → bloqueado.
    with pytest.raises(BlockedURLError):
        fetcher.get("https://localhost/feed")
    from app.ingest.http import GuardedNetworkBackend as Backend

    assert isinstance(fetcher.client._transport._pool._network_backend, Backend)


def test_robots_disallow(monkeypatch):
    def handler(request):
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nDisallow: /private/\n")
        return httpx.Response(200, text="<html></html>")

    fetcher = make_fetcher(handler)
    assert fetcher.robots_allowed("https://news.example.com/public/list")
    assert not fetcher.robots_allowed("https://news.example.com/private/list")


def test_robots_404_allows_and_5xx_blocks():
    fetcher = make_fetcher(lambda r: httpx.Response(404))
    assert fetcher.robots_allowed("https://news.example.com/x")
    fetcher = make_fetcher(lambda r: httpx.Response(503))
    assert not fetcher.robots_allowed("https://news.example.com/x")
