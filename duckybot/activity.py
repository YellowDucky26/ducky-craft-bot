"""Verkeerslog: alles wat de bot binnenkrijgt en verstuurt, voor de beheerpagina.

De laatste gebeurtenissen staan in het geheugen (voor de pagina en de live-stream) en
worden ook weggeschreven naar ``activity.jsonl`` in de datamap, zodat ze een herstart
overleven. Boven ``MAX_FILE_BYTES`` wordt het bestand geroteerd naar ``activity.1.jsonl``.
"""
import asyncio
import json
import logging
import os
import time
from collections import deque
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Iterable

log = logging.getLogger(__name__)

MAX_MEMORY = 2000
MAX_FILE_BYTES = 5 * 1024 * 1024
MAX_TEXT = 500

# Richting: "in" = naar de bot toe, "out" = van de bot af, "intern" = wat de bot zelf meldt.
DIRECTIONS = ("in", "out", "intern")
# Status: "ok", "fout" of "info" (waarschuwingen en meldingen zonder uitkomst).
STATUSES = ("ok", "fout", "info")


def short(text: Any, limit: int = MAX_TEXT) -> str:
    text = "" if text is None else str(text)
    return text if len(text) <= limit else text[: limit - 1] + "…"


@dataclass
class Event:
    id: int
    ts: float
    direction: str
    source: str         # discord, jellyseerr, jellyfin, ai, webhook, beheer, bot, http
    summary: str
    status: str = "ok"
    actor: str = ""     # wie: gebruiker, kanaal of afzender
    duration_ms: int | None = None
    detail: dict[str, Any] = field(default_factory=dict)


class ActivityLog:
    def __init__(self, data_dir: str | None, *, memory: int = MAX_MEMORY, max_file_bytes: int = MAX_FILE_BYTES):
        self._events: deque[Event] = deque(maxlen=memory)
        self._subscribers: set[asyncio.Queue[Event]] = set()
        self._max_file_bytes = max_file_bytes
        self._path = Path(data_dir) / "activity.jsonl" if data_dir else None
        self._next_id = 1
        self._load()

    # --- opslag ----------------------------------------------------------

    def _load(self) -> None:
        if not self._path or not self._path.exists():
            return
        try:
            lines = self._path.read_text(encoding="utf-8").splitlines()
        except OSError as exc:
            log.info("Verkeerslog lezen mislukt: %s", exc)
            return
        for line in lines[-self._events.maxlen:]:  # type: ignore[index]
            try:
                self._events.append(Event(**json.loads(line)))
            except (ValueError, TypeError):
                continue
        if self._events:
            self._next_id = self._events[-1].id + 1

    def _write(self, event: Event) -> None:
        if not self._path:
            return
        try:
            if self._path.exists() and self._path.stat().st_size > self._max_file_bytes:
                os.replace(self._path, self._path.with_name("activity.1.jsonl"))
            with self._path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(asdict(event), ensure_ascii=False) + "\n")
        except OSError:
            self._path = None  # niet blijven proberen; het geheugen werkt nog wel

    # --- vastleggen ------------------------------------------------------

    def record(
        self,
        direction: str,
        source: str,
        summary: str,
        *,
        status: str = "ok",
        actor: str = "",
        duration_ms: float | None = None,
        **detail: Any,
    ) -> Event:
        event = Event(
            id=self._next_id,
            ts=time.time(),
            direction=direction if direction in DIRECTIONS else "intern",
            source=source,
            summary=short(summary, 200),
            status=status if status in STATUSES else "info",
            actor=short(actor, 100),
            duration_ms=round(duration_ms) if duration_ms is not None else None,
            detail={k: short(v) if isinstance(v, str) else v for k, v in detail.items() if v not in (None, "", [], {})},
        )
        self._next_id += 1
        self._events.append(event)
        self._write(event)
        for queue in list(self._subscribers):
            try:
                queue.put_nowait(event)
            except asyncio.QueueFull:
                pass  # trage lezer: die mist een paar regels
        return event

    # --- lezen -----------------------------------------------------------

    def recent(
        self,
        limit: int = 200,
        *,
        before_id: int | None = None,
        direction: str | None = None,
        status: str | None = None,
        source: str | None = None,
        query: str | None = None,
    ) -> list[Event]:
        """Nieuwste eerst."""
        needle = query.casefold() if query else None
        out: list[Event] = []
        for event in reversed(self._events):
            if before_id is not None and event.id >= before_id:
                continue
            if direction and event.direction != direction:
                continue
            if status and event.status != status:
                continue
            if source and event.source != source:
                continue
            if needle and needle not in f"{event.summary} {event.actor} {json.dumps(event.detail, ensure_ascii=False)}".casefold():
                continue
            out.append(event)
            if len(out) >= limit:
                break
        return out

    def last(self, source: str, *, direction: str | None = None) -> Event | None:
        for event in reversed(self._events):
            if event.source == source and (direction is None or event.direction == direction):
                return event
        return None

    def counts(self, since: float) -> dict[str, int]:
        result = {"in": 0, "out": 0, "fout": 0}
        for event in reversed(self._events):
            if event.ts < since:
                break
            if event.direction in result:
                result[event.direction] += 1
            if event.status == "fout":
                result["fout"] += 1
        return result

    def subscribe(self) -> asyncio.Queue[Event]:
        queue: asyncio.Queue[Event] = asyncio.Queue(maxsize=500)
        self._subscribers.add(queue)
        return queue

    def unsubscribe(self, queue: asyncio.Queue[Event]) -> None:
        self._subscribers.discard(queue)


def as_dicts(events: Iterable[Event]) -> list[dict[str, Any]]:
    return [asdict(e) for e in events]


class ActivityLogHandler(logging.Handler):
    """Waarschuwingen en fouten uit de logging komen ook in het verkeerslog."""

    def __init__(self, activity: ActivityLog):
        super().__init__(level=logging.WARNING)
        self.traffic = activity

    def emit(self, record: logging.LogRecord) -> None:
        if record.name.startswith(("discord.gateway", "aiohttp.access")):
            return  # gateway-herverbindingen zijn ruis
        try:
            message = record.getMessage()
            detail: dict[str, Any] = {"logger": record.name}
            if record.exc_info and record.exc_info[1] is not None:
                detail["fout"] = f"{type(record.exc_info[1]).__name__}: {record.exc_info[1]}"
            self.traffic.record(
                "intern", "bot", message,
                status="fout" if record.levelno >= logging.ERROR else "info", **detail,
            )
        except Exception:  # noqa: BLE001 - logging mag nooit zelf crashen
            self.handleError(record)
