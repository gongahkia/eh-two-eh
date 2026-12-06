"""Download exact reference artifacts over one operator-configured HTTPS origin."""

import http.client
import socket
import ssl
from collections.abc import Callable
from contextlib import closing, suppress
from pathlib import Path
from tempfile import TemporaryFile
from threading import Timer
from time import monotonic
from typing import BinaryIO
from urllib.parse import urlsplit

from .errors import Code, ContentError, require
from .reference_offer_io import MAX_TRANSFER

_TRANSFER_TIMEOUT = 120
_RETRY = (
    "HTTPS artifact transfer unavailable. Retry with the same URL and trust options."
)


def fetch_artifact[T](
    url: str,
    decode: Callable[[BinaryIO], T],
    *,
    ca_file: Path | None = None,
    max_bytes: int = MAX_TRANSFER,
) -> T:
    with closing(HTTPSArtifacts(url, ca_file=ca_file)) as artifacts:
        return artifacts.fetch(decode, max_bytes=max_bytes)


class HTTPSArtifacts:
    """Reuse a connection only for sequential requests below the given base URL."""

    def __init__(self, url: str, *, ca_file: Path | None = None):
        require(
            url.isascii() and all(32 < ord(char) < 127 for char in url),
            Code.INVALID_CONTENT,
            "invalid HTTPS artifact URL bytes",
        )
        parts = urlsplit(url)
        require(
            parts.scheme == "https"
            and bool(parts.hostname)
            and parts.username is None
            and parts.password is None
            and "#" not in url
            and "?" not in url,
            Code.INVALID_CONTENT,
            "expected an explicit HTTPS artifact URL without credentials or query",
        )
        assert parts.hostname is not None
        context = ssl.create_default_context(
            cafile=None if ca_file is None else str(ca_file)
        )
        self._base = parts.path
        self._connection = http.client.HTTPSConnection(
            parts.hostname, parts.port, context=context, timeout=10
        )

    def close(self) -> None:
        self._connection.close()

    def fetch[T](
        self,
        decode: Callable[[BinaryIO], T],
        *,
        suffix: str = "",
        max_bytes: int = MAX_TRANSFER,
    ) -> T:
        path = self._base + suffix or "/"
        try:
            with TemporaryFile("w+b") as spool:
                deadline = monotonic() + _TRANSFER_TIMEOUT
                if not self._download(
                    path, max_bytes, spool, deadline, retry_stale=True
                ):
                    self._download(path, max_bytes, spool, deadline, retry_stale=False)
                spool.seek(0)
                return decode(spool)
        except ssl.SSLCertVerificationError as error:
            raise ContentError(
                Code.UNAVAILABLE,
                "HTTPS certificate verification failed. Check the server name and trusted CA file.",
            ) from error
        except (http.client.HTTPException, OSError) as error:
            raise ContentError(Code.UNAVAILABLE, _RETRY) from error

    def _download(
        self,
        path: str,
        max_bytes: int,
        spool: BinaryIO,
        deadline: float,
        *,
        retry_stale: bool,
    ) -> bool:
        connection = self._connection
        reused = connection.sock is not None
        if not reused:
            connection.connect()
        transport = connection.sock
        assert transport is not None
        complete = False
        expired = False

        def expire() -> None:
            nonlocal expired
            expired = True
            with suppress(OSError):
                transport.shutdown(socket.SHUT_RDWR)

        # Clip slow response headers as well as a slow body. The response
        # may take ownership of the socket after reading a Connection: close.
        waiting = deadline - monotonic()
        if waiting <= 0:
            connection.close()
            raise ContentError(Code.UNAVAILABLE, _RETRY)
        timer = Timer(waiting, expire)
        timer.daemon = True
        timer.start()
        try:
            try:
                connection.request("GET", path, headers={"Accept-Encoding": "identity"})
                response = connection.getresponse()
            except (BrokenPipeError, ConnectionResetError, ssl.SSLEOFError):
                # a server can close an idle keep-alive socket. reconnect once
                # before the headers complete, without retrying an interrupted body.
                if retry_stale and reused and monotonic() < deadline:
                    return False
                raise
            with response:
                require(
                    response.status == 200,
                    Code.UNAVAILABLE,
                    f"HTTPS artifact status {response.status}",
                )
                fields = response.headers.get_all("Content-Length")
                require(
                    fields is not None
                    and len(fields) == 1
                    and fields[0].isascii()
                    and fields[0].isdigit()
                    and len(fields[0]) <= 10
                    and response.getheader("Transfer-Encoding") is None
                    and response.getheader("Content-Encoding") in (None, "identity"),
                    Code.INVALID_ENCODING,
                    "expected one bounded identity HTTPS body length",
                )
                assert fields is not None
                remaining = int(fields[0])
                require(
                    1 <= remaining <= max_bytes,
                    Code.RESOURCE_LIMIT,
                    "HTTPS artifact size",
                )
                while remaining:
                    require(
                        monotonic() < deadline,
                        Code.UNAVAILABLE,
                        _RETRY,
                    )
                    chunk = response.read1(min(65536, remaining))
                    require(bool(chunk), Code.UNAVAILABLE, _RETRY)
                    spool.write(chunk)
                    remaining -= len(chunk)
                require(monotonic() < deadline, Code.UNAVAILABLE, _RETRY)
            complete = True
            return True
        finally:
            timer.cancel()
            timer.join()
            if not complete or expired:
                connection.close()
