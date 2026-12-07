"""Small polite HTTP getter for the calendar and headline sources. It identifies as a plain browser string like the
other adapters, waits between requests, and retries only what is worth retrying. A refusal is never worked around."""
from __future__ import annotations

import http.client
import time
import urllib.error
import urllib.request
from typing import Callable, Optional

from ..errors import DataError

USER_AGENT = "Mozilla/5.0"
TRANSIENT = (429, 500, 502, 503, 504)


def http_get(url: str, timeout: float = 30.0) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


class Fetcher:
    def __init__(self, opener: Optional[Callable[[str], bytes]] = None, pause: float = 2.0, retries: int = 3,
                 backoff: float = 4.0, sleep: Optional[Callable[[float], None]] = None,
                 log: Optional[Callable[[str], None]] = None):
        self.opener = opener or http_get
        self.pause, self.retries, self.backoff = pause, retries, backoff
        self.sleep = sleep or time.sleep
        self.log = log
        self.calls = 0

    def get(self, url: str) -> bytes:
        if self.calls:
            self.sleep(self.pause)
        self.calls += 1
        last: object = None
        for attempt in range(self.retries):
            try:
                return self.opener(url)
            except urllib.error.HTTPError as exc:
                if exc.code in (401, 403):
                    raise DataError("%s refused the request (HTTP %d). Not retrying and not working around it: the site "
                                    "may forbid automated retrieval, so get this data by hand." % (url, exc.code))
                if exc.code == 404:
                    raise DataError("%s was not found (HTTP 404)" % url)
                if exc.code not in TRANSIENT:
                    raise DataError("%s failed with HTTP %d" % (url, exc.code))
                last = "HTTP %d" % exc.code
            except (urllib.error.URLError, OSError, http.client.HTTPException) as exc:
                last = repr(exc)
            if attempt < self.retries - 1:
                wait = self.backoff * (2 ** attempt)
                if self.log:
                    self.log("  retry %d of %d for %s: %s, waiting %.0f s" % (attempt + 1, self.retries - 1, url, last, wait))
                self.sleep(wait)
        raise DataError("could not fetch %s after %d attempts: %s" % (url, self.retries, last))
