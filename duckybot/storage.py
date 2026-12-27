"""Opslag als JSON in de datamap: koppelingen (links.json) en bijgehouden status (state.json)."""
import asyncio
import json
import os
import tempfile
from pathlib import Path
from typing import Any


def write_json(path: Path, data: Any) -> None:
    """Atomisch schrijven: eerst een tijdelijk bestand, dan hernoemen."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.stem}-")
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump(data, fh, indent=2, ensure_ascii=False)
    os.replace(tmp, path)


class LinkStore:
    def __init__(self, data_dir: str):
        self._path = Path(data_dir) / "links.json"
        self._links: dict[str, dict] = {}
        if self._path.exists():
            self._links = json.loads(self._path.read_text(encoding="utf-8"))

    def _save(self) -> None:
        write_json(self._path, self._links)

    def check_writable(self) -> None:
        """Stop direct bij het starten als de datamap niet schrijfbaar is, niet pas bij /link."""
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.TemporaryFile(dir=self._path.parent, prefix=".schrijftest-"):
                pass
        except OSError as exc:
            uid = os.getuid() if hasattr(os, "getuid") else "?"
            raise SystemExit(
                f"Kan niet schrijven in de datamap {self._path.parent} ({exc.strerror}). "
                f"De bot draait als uid {uid}; geef die eigenaar van de map, "
                f"bijvoorbeeld: sudo chown {uid}:{uid} <map op de host>"
            ) from exc

    def get(self, discord_id: int) -> dict | None:
        return self._links.get(str(discord_id))

    def set(self, discord_id: int, seerr_id: int, name: str) -> None:
        self._links[str(discord_id)] = {"seerr_id": seerr_id, "name": name}
        self._save()

    def remove(self, discord_id: int) -> bool:
        if self._links.pop(str(discord_id), None) is None:
            return False
        self._save()
        return True

    def all(self) -> dict[int, dict]:
        return {int(discord_id): link for discord_id, link in self._links.items()}

    def discord_ids_for(self, *, seerr_id: int | None = None, name: str | None = None) -> list[int]:
        """Omgekeerd opzoeken: welke Discord-gebruikers horen bij deze Jellyseerr-gebruiker?"""
        wanted = name.casefold() if name else None
        return [
            int(discord_id)
            for discord_id, link in self._links.items()
            if (seerr_id is not None and link["seerr_id"] == seerr_id)
            or (wanted and link["name"].casefold() == wanted)
        ]


class StateStore:
    """Wat de bot moet onthouden tussen herstarts, zoals wanneer het laatste overzicht is verstuurd."""

    def __init__(self, data_dir: str):
        self._path = Path(data_dir) / "state.json"
        self._state: dict[str, Any] = {}
        if self._path.exists():
            self._state = json.loads(self._path.read_text(encoding="utf-8"))

    def get(self, key: str, default: Any = None) -> Any:
        return self._state.get(key, default)

    def set(self, key: str, value: Any) -> None:
        self._state[key] = value
        write_json(self._path, self._state)


class ModerationStore:
    """Moderatie-cases (waarschuwingen, time-outs, kicks, bans) in moderation.json."""

    def __init__(self, data_dir: str):
        self._path = Path(data_dir) / "moderation.json"
        self._data: dict[str, Any] = {"next_case": 1, "cases": []}
        if self._path.exists():
            self._data = json.loads(self._path.read_text(encoding="utf-8"))

    def add(
        self,
        action: str,
        *,
        user_id: int,
        user_name: str,
        moderator_id: int,
        moderator_name: str,
        reason: str,
        ts: str,
        minutes: int | None = None,
    ) -> dict[str, Any]:
        case = {
            "id": self._data["next_case"],
            "action": action,
            "user_id": user_id,
            "user_name": user_name,
            "moderator_id": moderator_id,
            "moderator_name": moderator_name,
            "reason": reason,
            "ts": ts,
        }
        if minutes is not None:
            case["minutes"] = minutes
        self._data["next_case"] += 1
        self._data["cases"].append(case)
        write_json(self._path, self._data)
        return case

    def get(self, case_id: int) -> dict[str, Any] | None:
        return next((c for c in self._data["cases"] if c["id"] == case_id), None)

    def remove(self, case_id: int) -> dict[str, Any] | None:
        case = self.get(case_id)
        if case:
            self._data["cases"].remove(case)
            write_json(self._path, self._data)
        return case

    def for_user(self, user_id: int, action: str | None = None) -> list[dict[str, Any]]:
        return [
            c for c in self._data["cases"]
            if c["user_id"] == user_id and (action is None or c["action"] == action)
        ]

    def recent(self, limit: int = 100) -> list[dict[str, Any]]:
        """Nieuwste eerst."""
        return list(reversed(self._data["cases"][-limit:]))

    def counts(self) -> dict[str, int]:
        out: dict[str, int] = {}
        for case in self._data["cases"]:
            out[case["action"]] = out.get(case["action"], 0) + 1
        return out


class UpdateStore:
    """Weekoverzichten van homelab-update (updates.json): regels per update en de berichten waar ze in staan."""

    def __init__(self, data_dir: str):
        self._path = Path(data_dir) / "updates.json"
        self.rows: dict[str, dict[str, Any]] = {}
        self.messages: dict[str, dict[str, Any]] = {}
        if self._path.exists():
            data = json.loads(self._path.read_text(encoding="utf-8"))
            self.rows, self.messages = data["rows"], data["messages"]

    def save(self) -> None:
        write_json(self._path, {"rows": self.rows, "messages": self.messages})

    def prune(self, before: float) -> bool:
        """Oude berichten vergeten, en regels die daardoor nergens meer in staan."""
        old = [m for m, x in self.messages.items() if x["created"] < before]
        for message_id in old:
            del self.messages[message_id]
        shown = {line.get("key") for m in self.messages.values() for line in m["lines"]}
        stale = [k for k, r in self.rows.items() if r["created"] < before and k not in shown]
        for key in stale:
            del self.rows[key]
        if old or stale:
            self.save()
        return bool(old or stale)


class ApprovalStore:
    """Akkoordverzoeken van de homelab-agent (approvals.json), met de hervat-URL van n8n."""

    def __init__(self, data_dir: str):
        self._path = Path(data_dir) / "approvals.json"
        self.rows: dict[str, dict[str, Any]] = {}
        if self._path.exists():
            self.rows = json.loads(self._path.read_text(encoding="utf-8"))

    def save(self) -> None:
        write_json(self._path, self.rows)


class ConversationStore:
    """Met wie de bot DM-gesprekken heeft, voor de beheerpagina (conversations.json).

    De berichten zelf staan in Discord en worden daar opgehaald; hier staat alleen de
    lijst: naam, laatste bericht, wanneer gelezen, en welke berichten via de beheerpagina
    zijn verstuurd. Discord kan een bot niet zelf vertellen met wie hij DM's heeft.
    """

    MAX_ADMIN_IDS = 2000

    def __init__(self, data_dir: str | None):
        self._path = Path(data_dir) / "conversations.json" if data_dir else None
        self._data: dict[str, Any] = {"users": {}, "admin_message_ids": []}
        if self._path and self._path.exists():
            self._data.update(json.loads(self._path.read_text(encoding="utf-8")))
        self._admin_ids = set(self._data["admin_message_ids"])
        self._subscribers: set[asyncio.Queue[dict[str, Any]]] = set()

    def _save(self) -> None:
        if self._path:
            write_json(self._path, self._data)

    def _publish(self, update: dict[str, Any]) -> None:
        for queue in list(self._subscribers):
            try:
                queue.put_nowait(update)
            except asyncio.QueueFull:
                pass

    def note(self, user_id: int, *, name: str, avatar: str | None, ts: float, preview: str, from_user: bool,
             message_id: int | None = None) -> None:
        """Een nieuw bericht in het DM-gesprek met ``user_id`` (van de gebruiker of van de bot)."""
        entry = self._data["users"].setdefault(str(user_id), {"read_ts": 0.0})
        entry.update(name=name, avatar=avatar, last_ts=ts, preview=preview[:200],
                     last_from="user" if from_user else "bot")
        if not from_user:
            entry["read_ts"] = max(entry.get("read_ts", 0.0), ts)  # eigen bericht = gelezen
        self._save()
        self._publish({"type": "dm", "user_id": str(user_id), "message_id": str(message_id) if message_id else None,
                       "from_user": from_user, "unread": self.unread_count()})

    def channel_activity(self, channel_id: int) -> None:
        """Nieuw bericht in een serverkanaal; alleen voor live bijwerken, er wordt niets opgeslagen."""
        if self._subscribers:
            self._publish({"type": "channel", "channel_id": str(channel_id)})

    def mark_read(self, user_id: int, ts: float) -> None:
        entry = self._data["users"].get(str(user_id))
        if entry and ts > entry.get("read_ts", 0.0):
            entry["read_ts"] = ts
            self._save()

    def add_admin_message(self, message_id: int) -> None:
        ids = self._data["admin_message_ids"]
        ids.append(message_id)
        del ids[:-self.MAX_ADMIN_IDS]
        self._admin_ids = set(ids)
        self._save()

    def sent_by_admin(self, message_id: int) -> bool:
        return message_id in self._admin_ids

    def get(self, user_id: int) -> dict[str, Any] | None:
        return self._data["users"].get(str(user_id))

    def all(self) -> list[dict[str, Any]]:
        """Nieuwste gesprek eerst."""
        rows = [
            {"user_id": uid, **entry, "unread": entry.get("last_from") == "user"
             and entry.get("last_ts", 0) > entry.get("read_ts", 0)}
            for uid, entry in self._data["users"].items()
        ]
        return sorted(rows, key=lambda r: r.get("last_ts", 0), reverse=True)

    def unread_count(self) -> int:
        return sum(1 for row in self.all() if row["unread"])

    def subscribe(self) -> "asyncio.Queue[dict[str, Any]]":
        queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=200)
        self._subscribers.add(queue)
        return queue

    def unsubscribe(self, queue: "asyncio.Queue[dict[str, Any]]") -> None:
        self._subscribers.discard(queue)
