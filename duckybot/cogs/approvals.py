"""Akkoord op commando's van de homelab-agent (n8n), met Uitvoeren en Afwijzen onder het verzoek.

n8n wacht op een geheime hervat-URL en stuurt het verzoek naar POST /agent/approval; na het uitvoeren
volgt de uitslag op /agent/result. De bot controleert wie er klikt en geeft de keuze intern door aan
n8n. De hervat-URL staat alleen in approvals.json, nooit in Discord.
"""
import asyncio
import logging
import re
import time
from typing import Any
from urllib.parse import urlsplit

import aiohttp
import discord
from discord.ext import commands, tasks

from ..bot import COLOR_INFO, DuckyBot
from ..storage import ApprovalStore

log = logging.getLogger(__name__)

WAITING, RUNNING, DONE, FAILED, DENIED, EXPIRED = "waiting", "running", "done", "failed", "denied", "expired"
LABELS = {
    WAITING: "⏳ wacht op akkoord", RUNNING: "🔄 bezig", DONE: "✅ uitgevoerd", FAILED: "❌ mislukt",
    DENIED: "⛔ afgewezen, niets uitgevoerd", EXPIRED: "⌛ verlopen, niets uitgevoerd",
}
MAX_ACTIONS = 10
MAX_COMMAND = 400            # zelfde grens als de executor
MAX_EMBED = 5700             # Discord: 6000 tekens per bericht, met ruimte voor een langere status
RESUME_TIMEOUT = 20
RESULT_TIMEOUT = 30 * 60     # n8n wacht zelf hooguit 15 minuten op de uitvoerdienst
KEEP = 30 * 86400
RETRIES, RETRY_DELAY = 4, 2  # n8n is net na het plaatsen soms nog niet aan het wachten


def text_of(value: Any, limit: int) -> str:
    return str(value or "").replace("\x00", "").strip()[:limit]


def parse_actions(value: Any) -> list[dict[str, str]]:
    """Alleen wat volledig en letterlijk te tonen is, kan met een knop worden goedgekeurd."""
    if not isinstance(value, list) or not 0 < len(value) <= MAX_ACTIONS:
        raise ValueError(f"1 tot {MAX_ACTIONS} acties verwacht")
    actions = []
    for a in value:
        host, command = (a.get("host"), a.get("command")) if isinstance(a, dict) else (None, None)
        if not isinstance(host, str) or not re.fullmatch(r"[a-z0-9-]{1,30}", host):
            raise ValueError("actie zonder geldige host")
        if not isinstance(command, str) or not command.strip() or len(command) > MAX_COMMAND:
            raise ValueError(f"commando ontbreekt of is langer dan {MAX_COMMAND} tekens")
        if "```" in command or not command.replace("\n", "").isprintable():
            raise ValueError("commando is niet letterlijk te tonen")
        reason = " ".join(text_of(a.get("reason"), 200).split())
        actions.append({"host": host, "command": command, "reason": reason})
    return actions


def resume_path(value: Any) -> str:
    """Alleen pad en token van de hervat-URL; het adres van n8n komt uit onze eigen configuratie."""
    parts = urlsplit(value) if isinstance(value, str) else urlsplit("")
    if not re.fullmatch(r"/webhook-waiting/[A-Za-z0-9-]{1,64}", parts.path) or not re.fullmatch(r"[\w=&%.-]{0,300}", parts.query):
        raise ValueError("ongeldige hervat-URL")
    return parts.path + (f"?{parts.query}" if parts.query else "")


class ApprovalButton(
    discord.ui.DynamicItem[discord.ui.Button],
    template=r"agent:(?P<action>ok|nee):(?P<key>[0-9]{1,20}-[0-9]{1,3})",
):
    """Uitvoeren of Afwijzen; blijft werken na een herstart."""

    def __init__(self, action: str, key: str, *, disabled: bool = False):
        ok = action == "ok"
        super().__init__(discord.ui.Button(
            label="Uitvoeren" if ok else "Afwijzen",
            style=discord.ButtonStyle.success if ok else discord.ButtonStyle.secondary,
            custom_id=f"agent:{action}:{key}", disabled=disabled,
        ))
        self.action = action
        self.key = key

    @classmethod
    async def from_custom_id(cls, interaction: discord.Interaction, item: discord.ui.Button, match: re.Match[str]):
        return cls(match["action"], match["key"])

    async def callback(self, interaction: discord.Interaction) -> None:
        cog = interaction.client.get_cog("Approvals")  # type: ignore[attr-defined]
        await cog.click(interaction, self.action, self.key)


class Approvals(commands.Cog):
    def __init__(self, bot: DuckyBot):
        self.bot = bot
        self.store = ApprovalStore(bot.config.data_dir)
        self._edit_locks: dict[str, asyncio.Lock] = {}

    async def cog_load(self) -> None:
        self.bot.add_dynamic_items(ApprovalButton)
        self.sweep.start()

    async def cog_unload(self) -> None:
        self.sweep.cancel()

    # --- weergave ----------------------------------------------------------

    def report_embed(self, row: dict[str, Any]) -> discord.Embed:
        embed = discord.Embed(title=row["title"], description=row["report"] or None, color=row["color"], url=row["url"])
        for name, value in row["info"]:
            embed.add_field(name=name, value=value, inline=False)
        if row["split"] and (over := len(embed) - MAX_EMBED) > 0:  # commando's staan hier niet in
            embed.description = f"{(embed.description or '')[:-over - 1]}…"
        return embed

    def request_embed(self, row: dict[str, Any]) -> discord.Embed:
        """Het verzoek met de status; het rapport staat erboven, of in een eigen bericht als het niet past."""
        embed = self.report_embed(row) if not row["split"] else discord.Embed(title=f"🛠️ {row['title']}"[:256], color=row["color"])
        for i, a in enumerate(row["actions"], 1):
            embed.add_field(name=f"{i}. {a['host']}", value=f"```bash\n{a['command']}\n```{a['reason']}", inline=False)
        if row["why"]:
            embed.add_field(name="Niet automatisch omdat", value="\n".join(f"• {w}" for w in row["why"]), inline=False)
        status = LABELS[row["status"]]
        if row["detail"]:
            status += f" · {row['detail']}"
        if row["by"]:
            status += f"\ndoor <@{row['by']}>"
        if row["status"] == WAITING:
            status += f"\ngeldig tot <t:{int(row['expires'])}:t>"
        embed.add_field(name="Status", value=status[:1024], inline=False)
        return embed

    def view(self, key: str) -> discord.ui.View:
        view = discord.ui.View(timeout=None)
        for action in ("ok", "nee"):
            view.add_item(ApprovalButton(action, key, disabled=self.store.rows[key]["status"] != WAITING))
        return view

    async def refresh(self, key: str) -> None:
        async with self._edit_locks.setdefault(key, asyncio.Lock()):
            row = self.store.rows.get(key)
            if row is None or not row["message_id"]:
                return
            row["dirty"] = True
            try:
                channel = await self.bot.channel(row["channel_id"])
                if channel is not None:
                    await channel.get_partial_message(row["message_id"]).edit(  # type: ignore[attr-defined]
                        embed=self.request_embed(row), view=self.view(key))
                    row["dirty"] = False
            except discord.NotFound:
                row["dirty"] = False
            except (discord.HTTPException, aiohttp.ClientError, OSError) as exc:
                log.warning("Akkoordverzoek %s bijwerken mislukt, later opnieuw: %s", key, exc)
            self.store.save()

    # --- van n8n --------------------------------------------------------------

    @staticmethod
    def key_of(payload: dict[str, Any]) -> str:
        execution, round_ = str(payload.get("execution") or ""), payload.get("round")
        if not re.fullmatch(r"[0-9]{1,20}", execution) or type(round_) is not int or not 0 < round_ < 1000:
            raise ValueError("execution of round is ongeldig")
        return f"{execution}-{round_}"

    async def handle_approval(self, payload: dict[str, Any]) -> bool:
        """Plaats het verzoek. False = niet gelukt; n8n valt dan terug op de weblinks."""
        key, now = self.key_of(payload), time.time()
        execution = key.split("-")[0]
        path = resume_path(payload.get("resume"))
        if path.split("?")[0] != f"/webhook-waiting/{execution}":
            raise ValueError("hervat-URL hoort niet bij deze uitvoering")
        hours = payload.get("valid_hours")
        if type(hours) not in (int, float) or not 0 < hours <= 48:
            raise ValueError("valid_hours is ongeldig")
        info, color = payload.get("info") or [], payload.get("color")
        if not isinstance(info, list) or not all(isinstance(f, dict) for f in info):
            raise ValueError("info is ongeldig")
        why = payload.get("why") if isinstance(payload.get("why"), list) else []
        url = payload.get("url")
        row: dict[str, Any] = {
            "title": text_of(payload.get("title"), 250) or "Homelab-agent", "report": text_of(payload.get("report"), 3500),
            "url": url if isinstance(url, str) and re.match(r"https?://\S+$", url) else None,
            "color": color if type(color) is int and 0 <= color <= 0xFFFFFF else COLOR_INFO,
            "info": [[text_of(f.get("name"), 200) or "-", text_of(f.get("value"), 1000) or "-"] for f in info[:3]],
            "actions": parse_actions(payload.get("actions")), "why": [text_of(w, 150) for w in why[:3]],
            "resume": path, "status": WAITING, "detail": "", "by": 0, "split": False, "dirty": False,
            "created": now, "expires": now + hours * 3600, "started": 0,
            "channel_id": self.bot.config.agent_channel_id, "message_id": 0,
        }
        if key in self.store.rows:
            raise ValueError("dit verzoek bestaat al")
        if len(self.request_embed(row)) > MAX_EMBED:
            row["split"] = True
            if len(self.request_embed(row)) > MAX_EMBED:
                raise ValueError("commando's passen niet in één bericht")
        # Dezelfde hervat-URL geldt voor alle rondes: een oud verzoek mag nooit een nieuwe ronde goedkeuren.
        older = [k for k, r in self.store.rows.items() if k.split("-")[0] == execution and r["status"] == WAITING]
        for k in older:
            self.store.rows[k].update(status=EXPIRED, detail="er is een nieuwer verzoek")
        self.store.rows[key] = row
        self.store.save()  # voor het versturen: een klik kan meteen komen

        quiet = discord.AllowedMentions.none()
        sent = True
        if row["split"]:
            sent = await self.bot.send_to(row["channel_id"], embed=self.report_embed(row), allowed_mentions=quiet)
        if sent:
            sent = await self.bot.send_to(row["channel_id"], embed=self.request_embed(row), view=self.view(key), allowed_mentions=quiet)
        if not sent:
            del self.store.rows[key]
            self.store.save()
            return False
        row["message_id"] = sent.id
        self.store.save()
        for k in older:
            await self.refresh(k)
        if row["status"] != WAITING:  # al geklikt tijdens het versturen
            await self.refresh(key)
        return True

    async def handle_result(self, payload: dict[str, Any]) -> bool:
        """Uitslag van n8n. False = dit verzoek ken ik niet."""
        row = self.store.rows.get(key := self.key_of(payload))
        if type(payload.get("ok")) is not bool:
            raise ValueError("ok ontbreekt")
        if row is None:
            return False
        done, total = payload.get("done"), len(row["actions"])
        detail = ""
        if not payload["ok"]:
            detail = f"{done} van {total} gelukt" if type(done) is int and 0 <= done <= total else "zie het resultaat hieronder"
        row.update(status=DONE if payload["ok"] else FAILED, detail=detail)
        self.store.save()
        await self.refresh(key)
        return True

    # --- knoppen ----------------------------------------------------------------

    async def click(self, interaction: discord.Interaction, action: str, key: str) -> None:
        async def refuse(text: str) -> None:
            await interaction.response.send_message(text, ephemeral=True)

        if interaction.user.id not in self.bot.config.prompt_user_ids:
            return await refuse("Deze knoppen zijn niet voor jou.")
        if not self.bot.config.approvals_enabled:
            return await refuse("Akkoord geven via de bot staat uit.")
        row = self.store.rows.get(key)
        if row is None:
            return await refuse("Dit verzoek ken ik niet meer.")
        if row["status"] != WAITING:
            return await refuse(f"Er verandert niets: dit verzoek staat al op {LABELS[row['status']]}.")
        if row["expires"] < time.time():
            row.update(status=EXPIRED, detail="")
        elif action == "ok":
            row.update(status=RUNNING, detail="", by=interaction.user.id, started=time.time())
        else:
            row.update(status=DENIED, detail="", by=interaction.user.id)
        # Tot hier geen await: een tweede klik ziet altijd de nieuwe status, ook na een herstart.
        self.store.save()
        try:
            await interaction.response.defer()
        except discord.HTTPException as exc:
            log.warning("Klik bevestigen mislukt: %s", exc)
        await self.refresh(key)
        if row["status"] == EXPIRED:
            return
        status, detail = await self._resume(row, key, action)
        log.info("Akkoordverzoek %s: %s door %s, n8n: %s %s", key, action, interaction.user.id, status, detail)
        if status == "ok" or row["status"] != RUNNING:
            return  # bij afwijzen voert n8n zonder antwoord ook niets uit
        if status == "refused":
            row.update(status=WAITING, detail=f"niet gestart: {detail}", by=0)
        elif status == "gone":
            row.update(status=EXPIRED, detail="n8n wacht niet meer op dit akkoord", by=0)
        else:
            row["detail"] = "geen bevestiging van n8n, ik wacht op de uitslag"
        self.store.save()
        await self.refresh(key)

    async def _resume(self, row: dict[str, Any], key: str, action: str) -> tuple[str, str]:
        """ok, refused (zeker niets gestart), gone (n8n wacht hier niet op) of unknown."""
        http = self.bot.http_session
        assert http is not None
        parts = urlsplit(self.bot.config.agent_url)
        sep = "&" if "?" in row["resume"] else "?"
        url = f"{parts.scheme}://{parts.netloc}{row['resume']}{sep}d={action}&r={key.split('-')[1]}&via=bot"
        try:
            for attempt in range(RETRIES):
                if attempt:
                    await asyncio.sleep(RETRY_DELAY)
                async with http.get(url, timeout=aiohttp.ClientTimeout(total=RESUME_TIMEOUT), allow_redirects=False) as resp:
                    if resp.status == 200:
                        return "ok", ""
                    if resp.status not in (404, 409):
                        return ("refused" if 400 <= resp.status < 500 else "unknown"), f"n8n gaf {resp.status}"
            return "gone", ""
        except aiohttp.ClientConnectorError:
            return "refused", "n8n niet bereikbaar"
        except (aiohttp.ClientError, TimeoutError) as exc:
            return "unknown", type(exc).__name__

    # --- periodiek ---------------------------------------------------------------

    @tasks.loop(minutes=5)
    async def sweep(self) -> None:
        try:
            await self.check_rows()
        except Exception:  # anders stopt de controle tot de volgende herstart
            log.exception("Controle van akkoordverzoeken mislukt")

    async def check_rows(self) -> None:
        now, changed = time.time(), []
        for key, row in self.store.rows.items():
            if row["status"] == WAITING and row["expires"] < now:
                row.update(status=EXPIRED, detail="")
            elif row["status"] == RUNNING and row["started"] + RESULT_TIMEOUT < now:
                row.update(status=FAILED, detail="geen uitslag van n8n binnen 30 minuten, kijk zelf")
            elif not row["dirty"]:
                continue
            changed.append(key)
        for key in changed:
            await self.refresh(key)
        for key in [k for k, r in self.store.rows.items() if r["created"] < now - KEEP]:
            del self.store.rows[key]
            self._edit_locks.pop(key, None)
            changed.append(key)
        if changed:
            self.store.save()

    @sweep.before_loop
    async def _wait_ready(self) -> None:
        await self.bot.wait_until_ready()


async def setup(bot: DuckyBot) -> None:
    await bot.add_cog(Approvals(bot))
