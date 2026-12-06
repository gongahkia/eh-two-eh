"""Download one exact reference artifact over operator-configured HTTPS."""

import http.client
import socket
import ssl
from collections.abc import Callable
from contextlib import suppress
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
        and not parts.fragment
        and not parts.query,
        Code.INVALID_CONTENT,
        "expected an explicit HTTPS artifact URL without credentials or query",
    )
    assert parts.hostname is not None
    context = ssl.create_default_context(
        cafile=None if ca_file is None else str(ca_file)
    )
    connection = http.client.HTTPSConnection(
        parts.hostname, parts.port, context=context, timeout=10
    )
    timer = None
    try:
        connection.connect()
        transport = connection.sock
        assert transport is not None

        def expire() -> None:
            with suppress(OSError):
                transport.shutdown(socket.SHUT_RDWR)

        # Clip slow response headers as well as a slow body. The response
        # may take ownership of the socket after reading a Connection: close.
        deadline = monotonic() + _TRANSFER_TIMEOUT
        timer = Timer(_TRANSFER_TIMEOUT, expire)
        timer.daemon = True
        timer.start()
        connection.request(
            "GET", parts.path or "/", headers={"Accept-Encoding": "identity"}
        )
        with connection.getresponse() as response:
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
            with TemporaryFile("w+b") as spool:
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
                spool.seek(0)
                return decode(spool)
    except ssl.SSLCertVerificationError as error:
        raise ContentError(
            Code.UNAVAILABLE,
            "HTTPS certificate verification failed. Check the server name and trusted CA file.",
        ) from error
    except (http.client.HTTPException, OSError) as error:
        raise ContentError(Code.UNAVAILABLE, _RETRY) from error
    finally:
        if timer is not None:
            timer.cancel()
        connection.close()
