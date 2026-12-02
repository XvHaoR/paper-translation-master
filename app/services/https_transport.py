"""Direct HTTPS connections can try another address before sending a request."""
from __future__ import annotations

import errno
import http.client
import socket
import ssl
import sys
import time
import urllib.request


class DirectHTTPSConnection(http.client.HTTPSConnection):
    def connect(self):
        if self._tunnel_host:
            return super().connect()

        addresses = list(dict.fromkeys(
            (family, kind, protocol, address)
            for family, kind, protocol, _, address in
            socket.getaddrinfo(self.host, self.port, type=socket.SOCK_STREAM)
        ))
        if not addresses:
            raise OSError("No addresses found for the HTTPS host")
        timeout = socket.getdefaulttimeout() if self.timeout is socket._GLOBAL_DEFAULT_TIMEOUT else self.timeout
        deadline = time.monotonic() + timeout if timeout is not None else None
        sys.audit("http.client.connect", self, self.host, self.port)

        for index, (family, kind, protocol, address) in enumerate(addresses):
            now = time.monotonic()
            attempt_end = now + (deadline - now) / (len(addresses) - index) if deadline is not None else None
            try:
                with socket.socket(family, kind, protocol) as sock:
                    sock.settimeout(self._remaining(attempt_end))
                    if self.source_address:
                        sock.bind(self.source_address)
                    sock.connect(address)
                    try:
                        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                    except OSError as error:
                        if error.errno != errno.ENOPROTOOPT:
                            raise
                    sock.settimeout(self._remaining(attempt_end))
                    # On success, the TLS socket takes ownership of the raw socket.
                    self.sock = self._context.wrap_socket(sock, server_hostname=self.host)
                    self.sock.settimeout(timeout)
                return
            except OSError as error:
                if self.sock is not None:
                    self.sock.close()
                    self.sock = None
                if isinstance(error, ssl.SSLError) and not isinstance(error, ssl.SSLEOFError):
                    raise
                if index + 1 == len(addresses):
                    raise

    @staticmethod
    def _remaining(deadline: float | None) -> float | None:
        if deadline is None:
            return None
        seconds = deadline - time.monotonic()
        if seconds <= 0:
            raise TimeoutError("HTTPS connection timed out")
        return seconds


class DirectHTTPSHandler(urllib.request.HTTPSHandler):
    def https_open(self, request):
        return self.do_open(DirectHTTPSConnection, request, context=self._context)
