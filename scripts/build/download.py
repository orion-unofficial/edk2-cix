"""Bounded transport retries for idempotent, independently validated GETs."""

import errno
import http.client
import random
import socket
import sys
import time
import urllib.error
import urllib.request


def transient(error):
    if isinstance(error, urllib.error.HTTPError):
        return error.code in {408, 429, 500, 502, 503, 504}
    if isinstance(error, urllib.error.URLError):
        error = error.reason
    return isinstance(error, (TimeoutError, ConnectionError, http.client.IncompleteRead)) or (
        isinstance(error, OSError) and error.errno in {errno.ETIMEDOUT, errno.ENETUNREACH, socket.EAI_AGAIN}
    )


def download(request, *, limit=16 * 1024 * 1024):
    for attempt in range(5):
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                data = response.read(limit + 1)
                if len(data) > limit:
                    raise OSError("response exceeds download limit")
                return data
        except (OSError, http.client.IncompleteRead) as error:
            if not transient(error) or attempt == 4:
                if isinstance(error, http.client.IncompleteRead):
                    raise OSError("incomplete HTTP response") from error
                raise
            delay = (2 ** attempt) * random.uniform(1, 2)
            if isinstance(error, urllib.error.HTTPError):
                hint = (error.headers or {}).get("Retry-After", "")
                error.close()
                if hint.isdecimal():
                    if int(hint) > 60:
                        raise
                    delay += int(hint)
            print(f"Transient GET failure, retry {attempt + 1}/4 in {delay:.1f}s", file=sys.stderr)
            time.sleep(delay)
