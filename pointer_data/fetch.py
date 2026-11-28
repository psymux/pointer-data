"""HTTP GET with retries, and the build's persistent cache directory."""

from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.request
from pathlib import Path

# Celestrak asks automated clients to identify themselves. Set
# POINTER_DATA_CONTACT (e.g. a repo URL) in the workflow to add a contact.
_CONTACT = os.environ.get("POINTER_DATA_CONTACT", "").strip()
USER_AGENT = "pointer-data/1" + (f" (+{_CONTACT})" if _CONTACT else "")


class FetchError(Exception):
    def __init__(self, message: str, status: int | None = None):
        super().__init__(message)
        self.status = status


def get(url: str, timeout: float = 90, retries: int = 2) -> str:
    """Return the body of url as text. Retries network errors and 5xx."""
    last: Exception | None = None
    for attempt in range(retries + 1):
        req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return resp.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as e:
            body = e.read().decode("utf-8", "replace")[:200].strip()
            if e.code < 500:  # 4xx won't change on a retry
                raise FetchError(f"HTTP {e.code} for {url}: {body}", e.code) from e
            last = FetchError(f"HTTP {e.code} for {url}: {body}", e.code)
        except (urllib.error.URLError, TimeoutError, ConnectionError) as e:
            last = e
        if attempt < retries:
            time.sleep(5 * (attempt + 1))
    raise FetchError(f"{url}: {last}")


class Cache:
    """Raw downloads and per-source state, kept between workflow runs.

    In GitHub Actions this directory is saved and restored with
    actions/cache, so a run only fetches what has gone stale. Losing it is
    harmless: the next run fetches everything again.
    """

    def __init__(self, root: Path):
        self.root = root
        self.root.mkdir(parents=True, exist_ok=True)
        self.state_path = root / "state.json"
        try:
            self.state = json.loads(self.state_path.read_text("utf-8"))
        except (FileNotFoundError, ValueError):
            self.state = {}

    def section(self, name: str) -> dict:
        return self.state.setdefault(name, {})

    def path(self, *parts: str) -> Path:
        p = self.root.joinpath(*parts)
        p.parent.mkdir(parents=True, exist_ok=True)
        return p

    def save(self) -> None:
        tmp = self.state_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.state, indent=1, sort_keys=True), "utf-8")
        tmp.replace(self.state_path)
