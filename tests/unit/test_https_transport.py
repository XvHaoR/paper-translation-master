"""Direct TLS failover stays before HTTP and preserves certificate checks."""
import socket
import ssl

import pytest

from app.services.https_transport import DirectHTTPSConnection


@pytest.mark.parametrize("certificate_error", [False, True])
def test_direct_tls_retries_only_recoverable_handshake_failure(monkeypatch, certificate_error):
    addresses = [("192.0.2.1", 443), ("192.0.2.2", 443)]
    attempted = []
    wrapped = []

    def lookup(host, port, *, type):
        assert (host, port, type) == ("api.example.test", 443, socket.SOCK_STREAM)
        return [(socket.AF_INET, type, 6, "", address) for address in addresses]

    class FakeSocket:
        def __enter__(self):
            return self

        def __exit__(self, *_):
            pass

        def settimeout(self, timeout):
            assert 0 < timeout <= 4

        def connect(self, address):
            attempted.append(address)

        def setsockopt(self, *_):
            pass

    def wrap(sock, *, server_hostname):
        assert server_hostname == "api.example.test"
        wrapped.append(attempted[-1])
        if len(wrapped) == 1:
            if certificate_error:
                raise ssl.SSLCertVerificationError("certificate rejected")
            raise ConnectionResetError("handshake reset before HTTP")
        return sock

    conn = DirectHTTPSConnection("api.example.test", timeout=4)
    monkeypatch.setattr(socket, "getaddrinfo", lookup)
    monkeypatch.setattr(socket, "socket", lambda *_: FakeSocket())
    monkeypatch.setattr(conn._context, "wrap_socket", wrap)

    if certificate_error:
        with pytest.raises(ssl.SSLCertVerificationError):
            conn.connect()
        assert attempted == addresses[:1]
    else:
        conn.connect()
        assert attempted == addresses
        assert conn.sock is not None


def test_https_connect_tunnel_uses_standard_proxy_path(monkeypatch):
    from http.client import HTTPSConnection

    calls = []
    conn = DirectHTTPSConnection("proxy.example.test")
    conn.set_tunnel("api.example.test")
    monkeypatch.setattr(HTTPSConnection, "connect", lambda self: calls.append(self._tunnel_host))
    conn.connect()
    assert calls == ["api.example.test"]
