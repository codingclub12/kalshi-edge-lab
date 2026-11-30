"""Read-only HTTP helper: GET JSON with retries, a polite delay and an optional disk cache.

Only GET is supported on purpose. Nothing in this package sends data to a market or book.
The one exception is the local Ollama call in `summary.py`, which goes to localhost only.
"""

import hashlib
import json
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

USER_AGENT = "kalshi-edge-lab-research/0.2"


class HttpError(RuntimeError):
    def __init__(self, status: int, url: str, body: str = ""):
        super().__init__(f"HTTP {status} for {redact(url)}: {body[:200]}")
        self.status = status


def redact(url: str) -> str:
    """Strip key-like query parameters so URLs can be printed or logged safely."""
    parts = urllib.parse.urlsplit(url)
    q = [
        (k, "REDACTED" if k.lower() in {"apikey", "api_key", "key", "token"} else v)
        for k, v in urllib.parse.parse_qsl(parts.query, keep_blank_values=True)
    ]
    return urllib.parse.urlunsplit(parts._replace(query=urllib.parse.urlencode(q)))


def get_json(
    url: str,
    *,
    params: dict | None = None,
    cache_dir: str | Path | None = None,
    max_age_s: float | None = None,
    retries: int = 3,
    delay_s: float = 0.0,
    want_headers: bool = False,
):
    """GET a URL and parse JSON.

    With `cache_dir`, responses are stored on disk keyed by the redacted URL, so a key never
    lands in a file name or file body. `max_age_s=None` means a cached copy never expires
    (right for finished games and settled markets).
    Returns the parsed body, or (body, headers) with `want_headers=True`.
    """
    if params:
        url = f"{url}{'&' if '?' in url else '?'}{urllib.parse.urlencode(params)}"
    cache_file = None
    if cache_dir is not None:
        digest = hashlib.sha256(redact(url).encode()).hexdigest()[:32]
        cache_file = Path(cache_dir) / f"{digest}.json"
        if cache_file.is_file() and (
            max_age_s is None or time.time() - cache_file.stat().st_mtime < max_age_s
        ):
            body = json.loads(cache_file.read_text(encoding="utf-8"))
            return (body, {}) if want_headers else body

    last: Exception | None = None
    for attempt in range(retries):
        if delay_s:
            time.sleep(delay_s)
        req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT}, method="GET")
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:  # noqa: S310 (fixed https hosts)
                body = json.load(resp)
                headers = dict(resp.headers.items())
            break
        except urllib.error.HTTPError as exc:
            text = exc.read().decode("utf-8", "replace")
            if exc.code == 429 or exc.code >= 500:
                last = HttpError(exc.code, url, text)
                time.sleep(2**attempt)
                continue
            raise HttpError(exc.code, url, text) from None
        except (urllib.error.URLError, TimeoutError) as exc:
            last = exc
            time.sleep(2**attempt)
    else:
        raise last  # type: ignore[misc]

    if cache_file is not None:
        cache_file.parent.mkdir(parents=True, exist_ok=True)
        cache_file.write_text(json.dumps(body), encoding="utf-8")
    return (body, headers) if want_headers else body
