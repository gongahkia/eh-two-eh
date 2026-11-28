"""Download one exact reference artifact over operator-configured HTTPS."""

import http.client
import ssl
from collections.abc import Callable
from pathlib import Path
from tempfile import TemporaryFile
from time import monotonic
from typing import BinaryIO
from urllib.parse import urlsplit

from .errors import Code, ContentError, require
from .reference_offer_io import MAX_TRANSFER


def fetch_artifact[T](
    url: str, decode: Callable[[BinaryIO], T], *, ca_file: Path | None = None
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
    try:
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
                1 <= remaining <= MAX_TRANSFER,
                Code.RESOURCE_LIMIT,
                "HTTPS artifact size",
            )
            deadline = monotonic() + 120
            with TemporaryFile("w+b") as spool:
                while remaining:
                    require(
                        monotonic() < deadline,
                        Code.UNAVAILABLE,
                        "HTTPS artifact deadline",
                    )
                    chunk = response.read1(min(65536, remaining))
                    require(
                        bool(chunk), Code.INVALID_ENCODING, "truncated HTTPS artifact"
                    )
                    spool.write(chunk)
                    remaining -= len(chunk)
                spool.seek(0)
                return decode(spool)
    except (http.client.HTTPException, OSError) as error:
        raise ContentError(
            Code.UNAVAILABLE, "HTTPS artifact transfer unavailable"
        ) from error
    finally:
        connection.close()
