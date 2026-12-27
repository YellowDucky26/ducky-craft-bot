"""Weekoverzicht van container-updates (homelab-update), met per container Bijwerken en Overslaan.

De hosts sturen het overzicht naar POST /updates/overview en later de uitslag naar /updates/result.
Per update hoort er een ondertekend token bij: alleen dat geeft de bot door aan de uitvoerdienst, die
het opnieuw controleert. Het token staat in updates.json; in de knop past alleen een korte sleutel.
"""
import asyncio
import hashlib
import hmac
import logging
import re
import time
from typing import Any

import aiohttp
import discord
from discord.ext import commands, tasks

from ..bot import COLOR_INFO, DuckyBot
from ..storage import UpdateStore

log = logging.getLogger(__name__)

WAITING, RUNNING, UPDATED, ROLLED_BACK, FAILED, SKIPPED, EXPIRED = (
    "waiting", "running", "updated", "rolled_back", "failed", "skipped", "expired")
LABELS = {
    WAITING: "⏳ wacht op akkoord", RUNNING: "🔄 bezig", UPDATED: "✅ bijgewerkt", ROLLED_BACK: "↩️ teruggezet",
    FAILED: "❌ mislukt", SKIPPED: "⛔ overgeslagen", EXPIRED: "⌛ verlopen",
}
RESULTS = (UPDATED, ROLLED_BACK, FAILED)

MAX_BUTTON_ROWS = 5          # Discord: vijf rijen knoppen per bericht, hier één rij per container
MAX_DESCRIPTION = 3900       # Discord: 4096
DETAIL_ROOM = 430            # ruimte die een regel later nodig kan hebben voor status en toelichting
START_TIMEOUT = 60           # seconden; de uitvoerdienst start alleen, de update zelf loopt los
RESULT_TIMEOUT = 3 * 3600    # daarna komt er waarschijnlijk geen uitslag meer
KEEP = 60 * 86400

TOKEN_FORMAT = {
    "h": r"[a-z0-9][a-z0-9-]{0,30}", "n": r"[A-Za-z0-9][A-Za-z0-9_.-]{0,120}",
    "d": r"[0-9a-f]{16}", "e": r"[0-9]{1,12}", "s": r"[0-9a-f]{32}",
}


def check_token(token: Any, secret: str, now: float) -> str:
    """'ok', 'expired' of 'invalid'."""
    if not secret or not isinstance(token, dict) or set(token) != set(TOKEN_FORMAT):
        return "invalid"
    if not all(isinstance(token[k], str) and re.fullmatch(p, token[k]) for k, p in TOKEN_FORMAT.items()):
        return "invalid"
    good = hmac.new(secret.encode(), "|".join(token[k] for k in "hnde").encode(), hashlib.sha256).hexdigest()[:32]
    if not hmac.compare_digest(good, token["s"]):
        return "invalid"
    return "expired" if int(token["e"]) < now else "ok"


def row_key(token: dict[str, str]) -> str:
    return hashlib.sha256("|".join(token[k] for k in "hnde").encode()).hexdigest()[:16]


def clean(value: Any, limit: int) -> str:
    """Eén regel zonder opmaak of links: versies en foutmeldingen komen deels uit images van anderen."""
    text = " ".join(str(value or "").split())[:limit]
    return re.sub(r"([\\*_`~|<>\[\]])", r"\\\1", text)


class UpdateButton(
    discord.ui.DynamicItem[discord.ui.Button],
    template=r"upd:(?P<action>go|skip):(?P<key>[0-9a-f]{16})",
):
    """Bijwerken of Overslaan voor één container; blijft werken na een herstart."""

    def __init__(self, action: str, key: str, *, name: str = "", row: int | None = None, disabled: bool = False):
        go = action == "go"
        super().__init__(discord.ui.Button(
            label=f"{'Bijwerken' if go else 'Overslaan'}: {name}"[:80],
            style=discord.ButtonStyle.success if go else discord.ButtonStyle.secondary,
            custom_id=f"upd:{action}:{key}", row=row, disabled=disabled,
        ))
        self.action = action
        self.key = key

    @classmethod
    async def from_custom_id(cls, interaction: discord.Interaction, item: discord.ui.Button, match: re.Match[str]):
        return cls(match["action"], match["key"])

    async def callback(self, interaction: discord.Interaction) -> None:
        cog = interaction.client.get_cog("Updates")  # type: ignore[attr-defined]
        await cog.click(interaction, self.action, self.key)


class Updates(commands.Cog):
    def __init__(self, bot: DuckyBot):
        self.bot = bot
        self.store = UpdateStore(bot.config.data_dir)
        self._overview_lock = asyncio.Lock()
        self._edit_locks: dict[str, asyncio.Lock] = {}

    async def cog_load(self) -> None:
        self.bot.add_dynamic_items(UpdateButton)
        self.sweep.start()

    async def cog_unload(self) -> None:
        self.sweep.cancel()

    # --- weergave ----------------------------------------------------------

    def line(self, key: str) -> str:
        row = self.store.rows[key]
        text = f"**{clean(row['name'], 120)}** {clean(row['text'], 150)}"
        if row["why"] and row["why"] != "akkoord nodig":  # dat zegt de status al
            text += f" · {clean(row['why'], 80)}"
        text += f"\n{LABELS[row['status']]}"
        if row["detail"]:
            text += f" · {clean(row['detail'], 200)}"
        return text

    def render(self, title: str, lines: list[dict[str, str]]) -> tuple[discord.Embed, discord.ui.View | None]:
        out, view, count = [], discord.ui.View(timeout=None), 0
        for entry in lines:
            if "key" not in entry:
                out.append(entry["text"])
                continue
            key = entry["key"]
            row = self.store.rows[key]
            out.append(self.line(key))
            for action in ("go", "skip"):
                view.add_item(UpdateButton(action, key, name=row["name"], row=count, disabled=row["status"] != WAITING))
            count += 1
        embed = discord.Embed(title=title[:256], description="\n".join(out)[:4096], color=COLOR_INFO)
        return embed, view if count else None

    def split(self, lines: list[dict[str, str]]) -> list[list[dict[str, str]]]:
        """Verdeel over berichten, zodat tekst en knoppen ook na een statuswijziging passen."""
        chunks: list[list[dict[str, str]]] = [[]]
        size = buttons = 0
        for entry in lines:
            has_buttons = "key" in entry
            length = 1 + (len(self.line(entry["key"])) + DETAIL_ROOM if has_buttons else len(entry["text"]))
            if chunks[-1] and (size + length > MAX_DESCRIPTION or buttons + has_buttons > MAX_BUTTON_ROWS):
                chunks.append([])
                size = buttons = 0
            chunks[-1].append(entry)
            size += length
            buttons += has_buttons
        return chunks

    async def refresh(self, *keys: str) -> None:
        """Werk alle berichten bij waar deze regels in staan."""
        wanted = set(keys)
        for message_id, message in list(self.store.messages.items()):
            if any(entry.get("key") in wanted for entry in message["lines"]):
                await self.refresh_message(message_id)

    async def refresh_message(self, message_id: str) -> None:
        message = self.store.messages.get(message_id)
        if message is None:
            return
        # Eén bewerking tegelijk, en pas binnen het slot opbouwen: zo wint altijd de laatste stand.
        async with self._edit_locks.setdefault(message_id, asyncio.Lock()):
            embed, view = self.render(message["title"], message["lines"])
            dirty = True
            try:
                channel = await self.bot.channel(message["channel_id"])
                if channel is not None:
                    await channel.get_partial_message(int(message_id)).edit(embed=embed, view=view)  # type: ignore[attr-defined]
                    dirty = False
            except discord.NotFound:
                log.info("Updateoverzicht %s is verwijderd", message_id)
                self.store.messages.pop(message_id, None)
            except (discord.HTTPException, aiohttp.ClientError, OSError) as exc:
                log.warning("Updateoverzicht %s bijwerken mislukt, later opnieuw: %s", message_id, exc)
            message["dirty"] = dirty
            self.store.save()

    # --- overzicht van een host --------------------------------------------

    async def handle_overview(self, payload: dict[str, Any]) -> bool:
        """Plaats het overzicht. False = niet (volledig) gelukt; er blijft dan niets van staan."""
        host = payload.get("host")
        items, system = payload.get("items"), payload.get("system") or []
        if not isinstance(host, str) or not re.fullmatch(TOKEN_FORMAT["h"], host):
            raise ValueError("host ontbreekt of is ongeldig")
        if not isinstance(items, list) or not isinstance(system, list) or len(items) > 200:
            raise ValueError("items of system is ongeldig")
        now = time.time()
        parsed = []
        for item in items:
            if not isinstance(item, dict) or not item.get("name"):
                raise ValueError("item zonder naam")
            token = item.get("token")
            if token is not None:
                if (state := check_token(token, self.bot.config.update_secret, now)) != "ok":
                    raise ValueError(f"token van {str(item['name'])[:80]}: {state}")
                if token["h"] != host or token["n"] != item["name"]:
                    raise ValueError(f"token hoort niet bij {str(item['name'])[:80]}")
            parsed.append((item, token))

        async with self._overview_lock:
            previous = [k for k, r in self.store.rows.items() if r["host"] == host and r["status"] == WAITING]
            new: list[str] = []
            with_buttons, without = [], []
            for item, token in parsed:
                if token is None:
                    icon = "🔒" if item.get("core") else "▫️"
                    why = f" · {clean(item.get('why'), 200)}" if item.get("why") else ""
                    without.append({"text": f"{icon} **{clean(item['name'], 120)}** {clean(item.get('text'), 150)}{why}"})
                    continue
                key = self.running_key(host, token["n"], token["d"])
                if key is None:
                    key = row_key(token)
                    if key in self.store.rows:
                        raise ValueError("dit overzicht is al geplaatst")
                    self.store.rows[key] = {
                        "host": host, "name": token["n"], "digest": token["d"], "token": token,
                        "text": str(item.get("text") or "")[:300], "why": str(item.get("why") or "")[:200],
                        "status": WAITING, "detail": "", "created": now, "started": 0,
                    }
                    new.append(key)
                with_buttons.append({"key": key})
            self.store.save()  # voor het versturen: een klik kan meteen komen

            title = f"📋 Weekoverzicht updates: {host}"
            lines = [{"text": clean(x, 300)} for x in system] + with_buttons + without
            sent: list[discord.Message] = []
            for chunk in self.split(lines) if lines else []:
                embed, view = self.render(title, chunk)
                kwargs: dict[str, Any] = {"embed": embed, "allowed_mentions": discord.AllowedMentions.none()}
                if view is not None:
                    kwargs["view"] = view
                message = await self.bot.send_to(self.bot.config.updates_channel_id, **kwargs)
                if message is None:
                    await self._undo(sent, new)
                    return False
                sent.append(message)
                self.store.messages[str(message.id)] = {
                    "channel_id": self.bot.config.updates_channel_id, "title": title, "lines": chunk,
                    "created": now, "dirty": False,
                }
            expired = [k for k in previous if self.store.rows[k]["status"] == WAITING]
            for key in expired:
                self.set_status(key, EXPIRED, "er is een nieuwer overzicht")
            self.store.save()
        # Ook regels waar tijdens het versturen al op geklikt is.
        await self.refresh(*expired, *(k for k in new if self.store.rows[k]["status"] != WAITING))
        return True

    async def _undo(self, sent: list[discord.Message], new: list[str]) -> None:
        """De host valt terug op de webhook; laat geen half overzicht met knoppen staan."""
        for message in sent:
            entry = self.store.messages.get(str(message.id))
            if entry and any(self.store.rows[x["key"]]["status"] != WAITING for x in entry["lines"] if "key" in x):
                continue  # hier is al iets gestart
            try:
                await message.delete()
            except discord.HTTPException as exc:
                log.warning("Half overzicht verwijderen mislukt: %s", exc)
                continue
            self.store.messages.pop(str(message.id), None)
        shown = {x.get("key") for m in self.store.messages.values() for x in m["lines"]}
        for key in new:
            if key not in shown and self.store.rows[key]["status"] == WAITING:
                del self.store.rows[key]
        self.store.save()

    # --- status --------------------------------------------------------------

    def set_status(self, key: str, status: str, detail: str = "") -> None:
        self.store.rows[key].update(status=status, detail=detail)

    def running_key(self, host: str, name: str, digest: str | None = None) -> str | None:
        return next((k for k, r in self.store.rows.items() if r["status"] == RUNNING and r["host"] == host
                     and r["name"] == name and digest in (None, r["digest"])), None)

    async def handle_result(self, payload: dict[str, Any]) -> bool:
        """Uitslag van de host. False = deze update staat in geen enkel overzicht."""
        host, name, digest, status = (payload.get(k) for k in ("host", "name", "digest", "status"))
        if status not in RESULTS or not all(isinstance(v, str) and v for v in (host, name, digest)):
            raise ValueError("host, name, digest of status is ongeldig")
        matches = [k for k, r in self.store.rows.items() if (r["host"], r["name"], r["digest"]) == (host, name, digest)]
        if not matches:
            return False
        rows = self.store.rows
        key = max(matches, key=lambda k: (rows[k]["status"] == RUNNING, rows[k]["started"], rows[k]["created"]))
        # Bij succes herhaalt de tekst alleen de versies; bij een fout staat er wat er misging.
        self.set_status(key, status, "" if status == UPDATED else str(payload.get("text") or "")[:300])
        self.store.save()
        await self.refresh(key)
        return True

    # --- knoppen ---------------------------------------------------------------

    async def click(self, interaction: discord.Interaction, action: str, key: str) -> None:
        async def refuse(text: str) -> None:
            await interaction.response.send_message(text, ephemeral=True)

        if interaction.user.id not in self.bot.config.prompt_user_ids:
            return await refuse("Deze knoppen zijn niet voor jou.")
        if not self.bot.config.updates_enabled:
            return await refuse("Updates via de bot staan uit.")
        row = self.store.rows.get(key)
        if row is None:
            return await refuse("Deze update ken ik niet meer. Gebruik het nieuwste overzicht.")
        if row["status"] != WAITING:
            return await refuse(f"Er verandert niets: {row['name']} staat al op {LABELS[row['status']]}.")
        token = row["token"]
        state = check_token(token, self.bot.config.update_secret, time.time())
        if state == "ok" and (token["h"], token["n"], token["d"]) != (row["host"], row["name"], row["digest"]):
            state = "invalid"
        if state == "invalid":
            log.warning("Ongeldige handtekening bij update %s op %s", row["name"], row["host"])
            return await refuse("De handtekening klopt niet; er is niets gestart.")
        if state == "expired":
            self.set_status(key, EXPIRED)
        elif action == "skip":
            self.set_status(key, SKIPPED)
        elif self.running_key(row["host"], row["name"]):
            return await refuse(f"{row['name']} wordt al bijgewerkt.")
        else:
            row["started"] = time.time()
            self.set_status(key, RUNNING)
        # Tot hier geen await: een tweede klik ziet altijd de nieuwe status, ook na een herstart.
        self.store.save()
        try:
            await interaction.response.defer()
        except discord.HTTPException as exc:
            log.warning("Klik bevestigen mislukt: %s", exc)
        await self.refresh(key)
        if row["status"] == RUNNING and action == "go":
            await self.start(key)

    async def start(self, key: str) -> None:
        """Laat de uitvoerdienst de update starten; alleen als zeker niets begon, kan het opnieuw."""
        row = self.store.rows[key]
        status, detail = await self._call_executor(row["token"])
        log.info("Update %s op %s: %s %s", row["name"], row["host"], status, detail)
        if row["status"] != RUNNING or status in ("started", "running"):
            return  # de uitslag kan er al zijn
        if status == "expired":
            self.set_status(key, EXPIRED)
        elif status in ("not_started", "invalid"):
            self.set_status(key, WAITING, f"niet gestart: {detail}")
        else:
            row["detail"] = "geen bevestiging van de start, ik wacht op de uitslag"
        self.store.save()
        await self.refresh(key)

    async def _call_executor(self, token: dict[str, str]) -> tuple[str, str]:
        cfg, http = self.bot.config, self.bot.http_session
        assert http is not None
        try:
            async with http.post(
                cfg.updates_exec_url, json={"confirm": True, "q": token}, headers={"X-Agent-Secret": cfg.prompt_exec_secret},
                timeout=aiohttp.ClientTimeout(total=START_TIMEOUT),
            ) as resp:
                if 400 <= resp.status < 500:
                    return "not_started", f"uitvoerdienst gaf {resp.status}"
                if resp.status != 200:
                    return "unknown", f"uitvoerdienst gaf {resp.status}"
                data = await resp.json(content_type=None)
                return str(data["status"]), str(data.get("detail") or "")[:200]
        except aiohttp.ClientConnectorError:
            return "not_started", "uitvoerdienst niet bereikbaar"
        except (aiohttp.ClientError, TimeoutError, ValueError, KeyError, TypeError, AttributeError) as exc:
            return "unknown", type(exc).__name__

    # --- periodiek ---------------------------------------------------------------

    @tasks.loop(minutes=5)
    async def sweep(self) -> None:
        try:
            await self.check_rows()
        except Exception:  # anders stopt de controle tot de volgende herstart
            log.exception("Controle van updates mislukt")

    async def check_rows(self) -> None:
        """Verlopen regels sluiten, wachten op een uitslag begrenzen en mislukte bewerkingen herhalen."""
        now, changed = time.time(), []
        for key, row in self.store.rows.items():
            if row["status"] == WAITING and int(row["token"]["e"]) < now:
                self.set_status(key, EXPIRED)
            elif row["status"] == RUNNING and row["started"] + RESULT_TIMEOUT < now:
                self.set_status(key, FAILED, "geen uitslag binnen 3 uur, kijk zelf op de host")
            else:
                continue
            changed.append(key)
        if changed:
            self.store.save()
        await self.refresh(*changed)
        for message_id in [m for m, x in self.store.messages.items() if x["dirty"]]:
            await self.refresh_message(message_id)
        if self.store.prune(now - KEEP):
            self._edit_locks = {k: v for k, v in self._edit_locks.items() if k in self.store.messages}

    @sweep.before_loop
    async def _wait_ready(self) -> None:
        await self.bot.wait_until_ready()


async def setup(bot: DuckyBot) -> None:
    await bot.add_cog(Updates(bot))
