"""Moderatie: waarschuwen, time-outs, kicken, bannen en opruimen, met genummerde cases en een modlog."""
import logging
import re
from datetime import timedelta
from typing import Any

import discord
from discord import app_commands
from discord.ext import commands

from ..bot import BOT_NAME, COLOR_ERROR, COLOR_INFO, COLOR_OK, COLOR_WARN, DuckyBot

log = logging.getLogger(__name__)

MAX_TIMEOUT = timedelta(days=28)  # Discord-limiet
DURATION_RE = re.compile(r"(\d+)\s*(w|d|u|h|m|min|s)?", re.IGNORECASE)
UNIT_SECONDS = {"w": 604800, "d": 86400, "u": 3600, "h": 3600, "m": 60, "min": 60, "s": 1, None: 60}

# actie -> (kop, kleur, wat het lid in de DM leest)
ACTIONS: dict[str, tuple[str, int, str | None]] = {
    "warn": ("⚠️ Waarschuwing", COLOR_WARN, "Je hebt een waarschuwing gekregen in **{guild}**."),
    "timeout": ("🔇 Time-out", COLOR_WARN, "Je hebt een time-out van {duration} gekregen in **{guild}**."),
    "untimeout": ("🔊 Time-out opgeheven", COLOR_OK, "Je time-out in **{guild}** is opgeheven."),
    "kick": ("👢 Gekickt", COLOR_ERROR, "Je bent gekickt uit **{guild}**."),
    "ban": ("🔨 Verbannen", COLOR_ERROR, "Je bent verbannen uit **{guild}**."),
    "unban": ("🕊️ Ban opgeheven", COLOR_OK, None),
    "purge": ("🧹 Berichten opgeruimd", COLOR_INFO, None),
    "unwarn": ("🧽 Waarschuwing ingetrokken", COLOR_OK, None),
}


def parse_duration(text: str) -> timedelta | None:
    """'10m', '2u', '1h30m', '3d', '1w' of alleen een getal (minuten). None als het niet klopt."""
    text = text.strip().lower().replace(" ", "")
    if not text:
        return None
    total = 0
    pos = 0
    for match in DURATION_RE.finditer(text):
        if match.start() != pos:
            return None
        total += int(match.group(1)) * UNIT_SECONDS[match.group(2)]
        pos = match.end()
    if pos != len(text) or total <= 0:
        return None
    return timedelta(seconds=total)


def format_duration(delta: timedelta) -> str:
    seconds = int(delta.total_seconds())
    parts = []
    for size, one, many in ((86400, "dag", "dagen"), (3600, "uur", "uur"), (60, "minuut", "minuten")):
        if seconds >= size:
            n, seconds = divmod(seconds, size)
            parts.append(f"{n} {one if n == 1 else many}")
    if seconds and not parts:
        parts.append(f"{seconds} seconden")
    return " en ".join(parts[:2]) if parts else "0 minuten"


def hierarchy_problem(actor: discord.Member, target: discord.Member, me: discord.Member) -> str | None:
    """Waarom ``actor`` (via de bot) ``target`` niet mag modereren, of None als het mag."""
    if target.id == actor.id:
        return "Jezelf modereren gaat niet."
    if target.id == me.id:
        return f"{BOT_NAME} gaat zichzelf niet modereren. 🦆"
    if target.id == target.guild.owner_id:
        return "De eigenaar van de server kun je niet modereren."
    if target.bot:
        return "Bots modereer je via de serverinstellingen, niet met dit commando."
    if actor.id != actor.guild.owner_id and target.top_role >= actor.top_role:
        return f"{target.mention} heeft een even hoge of hogere rol dan jij."
    if target.top_role >= me.top_role:
        return f"De rol van {BOT_NAME} staat niet boven die van {target.mention}; zet hem hoger in de rollenlijst."
    return None


def case_embed(case: dict[str, Any], *, extra: str = "") -> discord.Embed:
    heading, color, _ = ACTIONS.get(case["action"], (case["action"], COLOR_INFO, None))
    embed = discord.Embed(title=f"{heading} · case #{case['id']}", color=color)
    who = case["user_name"] if case["user_name"].startswith("#") else f"<@{case['user_id']}> ({case['user_name']})"
    embed.add_field(name="Kanaal" if who.startswith("#") else "Lid", value=who, inline=True)
    embed.add_field(name="Door", value=f"<@{case['moderator_id']}>" if case["moderator_id"] else case["moderator_name"], inline=True)
    if case.get("minutes"):
        embed.add_field(name="Duur", value=format_duration(timedelta(minutes=case["minutes"])), inline=True)
    embed.add_field(name="Reden", value=case["reason"] or "*geen reden opgegeven*", inline=False)
    if extra:
        embed.add_field(name="​", value=extra, inline=False)
    embed.set_footer(text=f"Lid-ID {case['user_id']}")
    return embed


class Moderation(commands.Cog):
    def __init__(self, bot: DuckyBot):
        self.bot = bot

    # --- hulpfuncties ------------------------------------------------------

    def is_moderator(self, user: discord.abc.User, permission: str) -> bool:
        if not isinstance(user, discord.Member):
            return False
        if self.bot.is_admin(user) or any(r.id in self.bot.config.mod_role_ids for r in user.roles):
            return True
        return getattr(user.guild_permissions, permission, False)

    async def check(self, interaction: discord.Interaction, permission: str, target: discord.Member | None = None) -> bool:
        """Mag dit? Zo niet, dan krijgt de gebruiker (alleen voor hem zichtbaar) te horen waarom."""
        problem = None
        if interaction.guild is None:
            problem = "Dit commando werkt alleen in de server."
        elif not self.is_moderator(interaction.user, permission):
            problem = "Dit commando is alleen voor moderators."
        elif target is not None:
            problem = hierarchy_problem(interaction.user, target, interaction.guild.me)  # type: ignore[arg-type]
        if problem:
            await interaction.response.send_message(f"❌ {problem}", ephemeral=True)
            return False
        return True

    def record(self, action: str, user: discord.abc.Snowflake, moderator: discord.abc.User | None, reason: str,
               minutes: int | None = None, name: str | None = None) -> dict[str, Any]:
        return self.bot.moderation.add(
            action,
            user_id=user.id, user_name=name or str(user),
            moderator_id=moderator.id if moderator else 0,
            moderator_name=str(moderator) if moderator else f"{BOT_NAME} (automatisch)",
            reason=reason, ts=discord.utils.utcnow().isoformat(), minutes=minutes,
        )

    async def modlog(self, case: dict[str, Any], extra: str = "") -> None:
        cfg = self.bot.config
        await self.bot.send_to(
            cfg.mod_log_channel_id or cfg.admin_channel_id,
            embed=case_embed(case, extra=extra), allowed_mentions=discord.AllowedMentions.none(),
        )

    async def notify_member(self, user: discord.abc.User, case: dict[str, Any], guild: discord.Guild) -> bool:
        """DM aan het lid; vóór een kick of ban, want daarna kan het niet meer."""
        _, color, text = ACTIONS[case["action"]]
        if text is None:
            return False
        duration = format_duration(timedelta(minutes=case["minutes"])) if case.get("minutes") else ""
        embed = discord.Embed(description=text.format(guild=guild.name, duration=duration), color=color)
        if case["reason"]:
            embed.add_field(name="Reden", value=case["reason"], inline=False)
        embed.set_footer(text=f"Case #{case['id']}")
        return await self.bot.dm(user.id, embed=embed)

    async def done(self, interaction: discord.Interaction, case: dict[str, Any], dm_sent: bool, extra: str = "") -> None:
        notes = [extra] if extra else []
        if ACTIONS[case["action"]][2] is not None:
            notes.append("Het lid heeft een DM gekregen." if dm_sent else "Het lid kon geen DM krijgen (DM's dicht).")
        embed = case_embed(case, extra=" ".join(notes))
        if interaction.response.is_done():
            await interaction.followup.send(embed=embed, ephemeral=True)
        else:
            await interaction.response.send_message(embed=embed, ephemeral=True)
        await self.modlog(case, extra)

    # --- waarschuwingen ----------------------------------------------------

    @app_commands.command(name="warn", description="(Mod) Warn a member")
    @app_commands.describe(member="Who gets the warning", reason="Why (the member sees this)")
    @app_commands.default_permissions(moderate_members=True)
    @app_commands.guild_only()
    async def warn(self, interaction: discord.Interaction, member: discord.Member,
                   reason: app_commands.Range[str, 1, 500]) -> None:
        if not await self.check(interaction, "moderate_members", member):
            return
        case = self.record("warn", member, interaction.user, reason)
        dm_sent = await self.notify_member(member, case, member.guild)
        warns = len(self.bot.moderation.for_user(member.id, "warn"))
        extra = f"Dit is waarschuwing nummer {warns}."
        await self.done(interaction, case, dm_sent, extra)
        await self.escalate(member, warns)

    async def escalate(self, member: discord.Member, warns: int) -> None:
        """Na elke WARN_TIMEOUT_AFTER waarschuwingen volgt automatisch een time-out."""
        cfg = self.bot.config
        if cfg.warn_timeout_after <= 0 or warns % cfg.warn_timeout_after != 0:
            return
        reason = f"Automatisch na {warns} waarschuwingen"
        try:
            await member.timeout(timedelta(minutes=cfg.warn_timeout_minutes), reason=reason)
        except discord.HTTPException as exc:
            log.warning("Automatische time-out voor %s mislukt: %s", member, exc)
            return
        case = self.record("timeout", member, None, reason, minutes=cfg.warn_timeout_minutes)
        await self.notify_member(member, case, member.guild)
        await self.modlog(case)

    @app_commands.command(name="warnings", description="(Mod) Show the moderation history of a member")
    @app_commands.default_permissions(moderate_members=True)
    @app_commands.guild_only()
    async def warnings(self, interaction: discord.Interaction, member: discord.User) -> None:
        if not await self.check(interaction, "moderate_members"):
            return
        cases = self.bot.moderation.for_user(member.id)
        embed = discord.Embed(title=f"Moderatie van {member}", color=COLOR_INFO)
        embed.set_thumbnail(url=member.display_avatar.url)
        if not cases:
            embed.description = "Schone lei: geen waarschuwingen of andere acties. 🦆"
        else:
            lines = []
            for case in reversed(cases[-15:]):
                heading = ACTIONS.get(case["action"], (case["action"],))[0]
                when = discord.utils.format_dt(discord.utils.parse_time(case["ts"]), "d")
                lines.append(f"**#{case['id']}** {heading} · {when}\n{case['reason'] or '*geen reden*'}")
            embed.description = "\n\n".join(lines)[:4000]
            embed.set_footer(text=f"{len(self.bot.moderation.for_user(member.id, 'warn'))} waarschuwing(en), "
                                  f"{len(cases)} case(s) in totaal")
        await interaction.response.send_message(embed=embed, ephemeral=True)

    @app_commands.command(name="unwarn", description="(Mod) Withdraw a warning by its case number")
    @app_commands.describe(case="Case number of the warning")
    @app_commands.default_permissions(moderate_members=True)
    @app_commands.guild_only()
    async def unwarn(self, interaction: discord.Interaction, case: app_commands.Range[int, 1]) -> None:
        if not await self.check(interaction, "moderate_members"):
            return
        found = self.bot.moderation.get(case)
        if not found or found["action"] != "warn":
            await interaction.response.send_message(f"❌ Case #{case} is geen waarschuwing.", ephemeral=True)
            return
        self.bot.moderation.remove(case)
        log_case = self.record("unwarn", discord.Object(found["user_id"]), interaction.user,
                               f"Waarschuwing #{case} ingetrokken: {found['reason']}", name=found["user_name"])
        await self.done(interaction, log_case, False)

    # --- time-outs ---------------------------------------------------------

    @app_commands.command(name="timeout", description="(Mod) Mute a member for a while")
    @app_commands.describe(member="Who", duration="How long, e.g. 10m, 2h, 1d (max 28d)", reason="Why")
    @app_commands.default_permissions(moderate_members=True)
    @app_commands.guild_only()
    async def timeout(self, interaction: discord.Interaction, member: discord.Member, duration: str,
                      reason: app_commands.Range[str, 0, 500] = "") -> None:
        if not await self.check(interaction, "moderate_members", member):
            return
        delta = parse_duration(duration)
        if delta is None or delta > MAX_TIMEOUT:
            await interaction.response.send_message(
                "❌ Geef een duur als `10m`, `2u`, `1d` of `1w`; hooguit 28 dagen.", ephemeral=True)
            return
        try:
            await member.timeout(delta, reason=reason or None)
        except discord.HTTPException as exc:
            await interaction.response.send_message(f"❌ Time-out geven mislukt: {exc.text or exc}", ephemeral=True)
            return
        case = self.record("timeout", member, interaction.user, reason, minutes=max(1, round(delta.total_seconds() / 60)))
        await self.done(interaction, case, await self.notify_member(member, case, member.guild))

    @app_commands.command(name="untimeout", description="(Mod) Lift a member's timeout")
    @app_commands.default_permissions(moderate_members=True)
    @app_commands.guild_only()
    async def untimeout(self, interaction: discord.Interaction, member: discord.Member,
                        reason: app_commands.Range[str, 0, 500] = "") -> None:
        if not await self.check(interaction, "moderate_members", member):
            return
        if not member.is_timed_out():
            await interaction.response.send_message(f"{member.mention} heeft geen time-out.", ephemeral=True)
            return
        await member.timeout(None, reason=reason or None)
        case = self.record("untimeout", member, interaction.user, reason)
        await self.done(interaction, case, await self.notify_member(member, case, member.guild))

    # --- kick en ban -------------------------------------------------------

    @app_commands.command(name="kick", description="(Mod) Remove a member from the server")
    @app_commands.default_permissions(kick_members=True)
    @app_commands.guild_only()
    async def kick(self, interaction: discord.Interaction, member: discord.Member,
                   reason: app_commands.Range[str, 0, 500] = "") -> None:
        if not await self.check(interaction, "kick_members", member):
            return
        case = self.record("kick", member, interaction.user, reason)
        dm_sent = await self.notify_member(member, case, member.guild)
        try:
            await member.kick(reason=f"{interaction.user}: {reason}" if reason else str(interaction.user))
        except discord.HTTPException as exc:
            self.bot.moderation.remove(case["id"])
            await interaction.response.send_message(f"❌ Kicken mislukt: {exc.text or exc}", ephemeral=True)
            return
        await self.done(interaction, case, dm_sent)

    @app_commands.command(name="ban", description="(Mod) Ban someone from the server")
    @app_commands.describe(user="Member or user ID", delete_days="Delete their messages of the last days (0-7)")
    @app_commands.default_permissions(ban_members=True)
    @app_commands.guild_only()
    async def ban(self, interaction: discord.Interaction, user: discord.User,
                  reason: app_commands.Range[str, 0, 500] = "",
                  delete_days: app_commands.Range[int, 0, 7] = 0) -> None:
        member = interaction.guild.get_member(user.id) if interaction.guild else None
        if not await self.check(interaction, "ban_members", member):
            return
        case = self.record("ban", user, interaction.user, reason)
        dm_sent = await self.notify_member(user, case, interaction.guild) if member else False  # type: ignore[arg-type]
        try:
            await interaction.guild.ban(  # type: ignore[union-attr]
                user, reason=f"{interaction.user}: {reason}" if reason else str(interaction.user),
                delete_message_seconds=delete_days * 86400,
            )
        except discord.HTTPException as exc:
            self.bot.moderation.remove(case["id"])
            await interaction.response.send_message(f"❌ Bannen mislukt: {exc.text or exc}", ephemeral=True)
            return
        await self.done(interaction, case, dm_sent)

    @app_commands.command(name="unban", description="(Mod) Lift a ban")
    @app_commands.describe(user_id="The Discord user ID of the banned person")
    @app_commands.default_permissions(ban_members=True)
    @app_commands.guild_only()
    async def unban(self, interaction: discord.Interaction, user_id: str,
                    reason: app_commands.Range[str, 0, 500] = "") -> None:
        if not await self.check(interaction, "ban_members"):
            return
        if not user_id.strip().isdigit():
            await interaction.response.send_message("❌ Geef het gebruikers-ID (een getal).", ephemeral=True)
            return
        user = discord.Object(int(user_id.strip()))
        try:
            await interaction.guild.unban(user, reason=reason or None)  # type: ignore[union-attr]
        except discord.NotFound:
            await interaction.response.send_message("❌ Die gebruiker is niet verbannen.", ephemeral=True)
            return
        try:
            name = str(await self.bot.fetch_user(user.id))
        except discord.HTTPException:
            name = user_id
        case = self.record("unban", user, interaction.user, reason, name=name)
        await self.done(interaction, case, False)

    # --- kanalen -----------------------------------------------------------

    @app_commands.command(name="purge", description="(Mod) Delete recent messages in this channel")
    @app_commands.describe(amount="How many messages to check (1-100)", member="Only messages from this member")
    @app_commands.default_permissions(manage_messages=True)
    @app_commands.guild_only()
    async def purge(self, interaction: discord.Interaction, amount: app_commands.Range[int, 1, 100],
                    member: discord.Member | None = None) -> None:
        if not await self.check(interaction, "manage_messages"):
            return
        channel = interaction.channel
        if not isinstance(channel, (discord.TextChannel, discord.Thread, discord.VoiceChannel)):
            await interaction.response.send_message("❌ Hier kan ik geen berichten opruimen.", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        check = (lambda m: m.author.id == member.id) if member else (lambda m: True)
        try:
            # Discord verwijdert in bulk alleen berichten jonger dan 14 dagen.
            deleted = await channel.purge(limit=amount, check=check, reason=f"/purge door {interaction.user}")
        except discord.HTTPException as exc:
            await interaction.followup.send(f"❌ Opruimen mislukt: {exc.text or exc}", ephemeral=True)
            return
        case = self.record("purge", member or channel, interaction.user,
                           f"{len(deleted)} bericht(en) in #{channel.name}" + (f" van {member}" if member else ""),
                           name=None if member else f"#{channel.name}")
        await self.done(interaction, case, False)

    @app_commands.command(name="slowmode", description="(Mod) Set slow mode for this channel (0 = off)")
    @app_commands.describe(seconds="Seconds between messages per member (0-21600)")
    @app_commands.default_permissions(manage_channels=True)
    @app_commands.guild_only()
    async def slowmode(self, interaction: discord.Interaction, seconds: app_commands.Range[int, 0, 21600]) -> None:
        if not await self.check(interaction, "manage_channels"):
            return
        channel = interaction.channel
        if not isinstance(channel, (discord.TextChannel, discord.Thread, discord.VoiceChannel)):
            await interaction.response.send_message("❌ Dit kanaal heeft geen slowmode.", ephemeral=True)
            return
        await channel.edit(slowmode_delay=seconds, reason=f"/slowmode door {interaction.user}")
        text = "uit" if seconds == 0 else f"{seconds} seconden"
        await interaction.response.send_message(f"🐌 Slowmode in {channel.mention}: {text}.")


async def setup(bot: DuckyBot) -> None:
    await bot.add_cog(Moderation(bot))
