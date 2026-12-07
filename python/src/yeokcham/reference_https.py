"""Download exact reference artifacts over one operator-configured HTTPS origin."""

import http.client
import socket
import ssl
from collections.abc import Callable, Iterable
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import ExitStack, closing, suppress
from pathlib import Path
from queue import LifoQueue
from tempfile import TemporaryFile
from threading import Timer
from time import monotonic
from typing import BinaryIO
from urllib.parse import urlsplit

from . import codec
from .content import PREFETCH_WINDOW
from .errors import Code, ContentError, require
from .identities import StoredObjectId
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

    def __init__(
        self,
        url: str,
        *,
        ca_file: Path | None = None,
        _context: ssl.SSLContext | None = None,
    ):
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
        self._context = _context or ssl.create_default_context(
            cafile=None if ca_file is None else str(ca_file)
        )
        self._url = url
        self._base = parts.path
        self._connection = http.client.HTTPSConnection(
            parts.hostname, parts.port, context=self._context, timeout=10
        )
        self._cancelled = False
        self._transport: socket.socket | None = None

    def _peer(self) -> "HTTPSArtifacts":
        return HTTPSArtifacts(self._url, _context=self._context)

    def _cancel(self) -> None:
        self._cancelled = True
        transport = self._transport
        if transport is not None:
            with suppress(OSError):
                transport.shutdown(socket.SHUT_RDWR)

    def close(self) -> None:
        self._connection.close()

    def fetch[T](
        self,
        decode: Callable[[BinaryIO], T],
        *,
        suffix: str = "",
        max_bytes: int = MAX_TRANSFER,
    ) -> T:
        with self._spool(suffix, max_bytes) as spool:
            try:
                return decode(spool)
            except (http.client.HTTPException, OSError) as error:
                raise ContentError(Code.UNAVAILABLE, _RETRY) from error

    def _spool(self, suffix: str, max_bytes: int) -> BinaryIO:
        path = self._base + suffix or "/"
        try:
            with ExitStack() as cleanup:
                spool = cleanup.enter_context(TemporaryFile("w+b"))
                deadline = monotonic() + _TRANSFER_TIMEOUT
                if not self._download(
                    path, max_bytes, spool, deadline, retry_stale=True
                ):
                    self._download(path, max_bytes, spool, deadline, retry_stale=False)
                spool.seek(0)
                cleanup.pop_all()
                return spool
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
        require(not self._cancelled, Code.UNAVAILABLE, _RETRY)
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
        self._transport = transport
        timer.start()
        try:
            require(not self._cancelled, Code.UNAVAILABLE, _RETRY)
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
            self._transport = None
            timer.cancel()
            timer.join()
            if not complete or expired:
                connection.close()


class HTTPSObjectReads:
    """Download a bounded number of siblings while the caller verifies in order."""

    def __init__(self, primary: HTTPSArtifacts):
        self._primary = primary
        self._peers = [primary._peer() for _ in range(PREFETCH_WINDOW - 1)]
        self._available: LifoQueue[HTTPSArtifacts] = LifoQueue()
        for peer in self._peers:
            self._available.put(peer)
        self._workers = ThreadPoolExecutor(max_workers=len(self._peers))
        self._pending: dict[StoredObjectId, Future[BinaryIO]] = {}

    def prefetch(self, identities: Iterable[StoredObjectId]) -> None:
        for identity in identities:
            if len(self._pending) == len(self._peers):
                break
            if identity not in self._pending:
                self._pending[identity] = self._workers.submit(self._download, identity)

    def fetch(self, identity: StoredObjectId) -> bytes:
        future = self._pending.get(identity)
        if future is None:
            return self._primary.fetch(
                lambda stream: stream.read(),
                suffix="/objects/" + identity.hex(),
                max_bytes=codec.MAX_OBJECT,
            )
        try:
            with future.result() as spool:
                return spool.read()
        except OSError as error:
            raise ContentError(Code.UNAVAILABLE, _RETRY) from error
        finally:
            if future.done():
                del self._pending[identity]

    def _download(self, identity: StoredObjectId) -> BinaryIO:
        peer = self._available.get()
        try:
            return peer._spool("/objects/" + identity.hex(), codec.MAX_OBJECT)
        finally:
            self._available.put(peer)

    def close(self) -> None:
        for peer in self._peers:
            peer._cancel()
        self._workers.shutdown(cancel_futures=True)
        for future in self._pending.values():
            if not future.cancelled() and future.exception() is None:
                future.result().close()
        self._pending.clear()
        for peer in self._peers:
            peer.close()
