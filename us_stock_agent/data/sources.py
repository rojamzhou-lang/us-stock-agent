"""Thread-safe numbered citation registry ([S1], [S2], ...) for grounded reporting."""

from __future__ import annotations

import threading
from collections.abc import Callable
from typing import TypeVar

from us_stock_agent.models import Citation

_T = TypeVar("_T")


def run_with_timeout(fn: Callable[[], _T], timeout_sec: float, default: _T) -> _T:
    """Execute `fn` in a daemon thread and return `default` if it times out or raises."""
    result: list[_T] = []

    def _target() -> None:
        try:
            result.append(fn())
        except Exception:
            pass

    thread = threading.Thread(target=_target, daemon=True)
    thread.start()
    thread.join(timeout=timeout_sec)
    return result[0] if result else default


class CitationRegistry:
    """Assigns sequential [S1], [S2], ... IDs with deduplication."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._index: dict[tuple[str, str, str | None], str] = {}
        self._citations: list[Citation] = []

    def register(
        self,
        source: str,
        title: str,
        url: str | None = None,
        date: str | None = None,
    ) -> str:
        """Register a source and return its citation ID (e.g. 'S1')."""
        key = (source.strip(), title.strip(), url.strip() if url else None)
        with self._lock:
            if key in self._index:
                return self._index[key]
            cid = f"S{len(self._citations) + 1}"
            citation = Citation(
                id=cid,
                source=source.strip(),
                title=title.strip(),
                url=url.strip() if url else None,
                date=date,
            )
            self._index[key] = cid
            self._citations.append(citation)
            return cid

    def list_citations(self) -> list[Citation]:
        """Return all registered citations in order."""
        with self._lock:
            return list(self._citations)

    def format_reference_block(self, ids: list[str] | None = None) -> str:
        """Format selected (or all) citations as concise prompt reference lines."""
        with self._lock:
            items = self._citations
            if ids is not None:
                allowed = set(ids)
                items = [c for c in items if c.id in allowed]
        lines = []
        for c in items:
            date_part = f" ({c.date})" if c.date else ""
            url_part = f" - {c.url}" if c.url else ""
            lines.append(f"[{c.id}] {c.source}: {c.title}{date_part}{url_part}")
        return "\n".join(lines)
