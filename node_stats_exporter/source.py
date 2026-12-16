"""Load a Yanic raw.json from a file or URL, with a small time-based cache."""

from __future__ import annotations

import json
import logging
import threading
import time
import urllib.request
from dataclasses import dataclass
from typing import Callable, Optional

from .model import Settings, Snapshot, build_snapshot

log = logging.getLogger(__name__)


class SourceError(Exception):
    """The raw.json could not be fetched or is not a Yanic raw.json."""


def load_raw_json(location: str, timeout: float) -> dict:
    try:
        if location.startswith(("http://", "https://")):
            request = urllib.request.Request(location, headers={"User-Agent": "node-stats-exporter"})
            with urllib.request.urlopen(request, timeout=timeout) as response:
                data = json.load(response)
        else:
            with open(location, encoding="utf-8") as handle:
                data = json.load(handle)
    except (OSError, ValueError) as exc:  # ValueError covers JSONDecodeError and bad URLs
        raise SourceError(f"cannot load {location}: {exc}") from exc

    if not isinstance(data, dict) or not isinstance(data.get("nodes"), list):
        raise SourceError(f"{location} is not a Yanic raw.json (expected an object with a 'nodes' list)")
    return data


@dataclass
class LoadResult:
    snapshot: Optional[Snapshot]
    success: bool
    duration: float
    loaded_at: float


class SnapshotCache:
    """Fetches and aggregates at most once per ``ttl`` seconds.

    Failed loads are not served from cache: Prometheus should see ``up == 0``
    rather than stale numbers.
    """

    def __init__(self, location: str, settings: Settings, ttl: float = 30.0, timeout: float = 10.0,
                 clock: Callable[[], float] = time.monotonic):
        self.location = location
        self.settings = settings
        self.ttl = ttl
        self.timeout = timeout
        self._clock = clock
        self._lock = threading.Lock()
        self._result: Optional[LoadResult] = None

    def get(self) -> LoadResult:
        with self._lock:
            now = self._clock()
            if self._result is not None and self._result.success and now - self._result.loaded_at < self.ttl:
                return self._result
            start = time.monotonic()
            try:
                snapshot = build_snapshot(load_raw_json(self.location, self.timeout), self.settings)
                success = True
            except SourceError as exc:
                log.error("%s", exc)
                snapshot, success = None, False
            self._result = LoadResult(snapshot, success, time.monotonic() - start, now)
            return self._result
