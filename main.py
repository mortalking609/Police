import os
import asyncio
import datetime
from dotenv import load_dotenv
import discord
from discord import app_commands
from discord.ext import commands

import db
from anti_spam import SpamChecker, SpamConfig
from appeals import (
    AppealView, build_appeal_embed,
    DecisionModal, InfoModal, dm_sessions,
    STATUS_LABEL,
)

load_dotenv()

TOKEN = os.getenv("DISCORD_TOKEN")

intents = discord.Intents.default()
intents.message_content = True
intents.members = True

bot = commands.Bot(command_prefix="!", intents=intents)
spam = SpamChecker()

MUTE_DURATION = SpamConfig.MUTE_DURATION

ACTION_EMOJI = {
    "warn":            "⚠️",
    "timeout":         "⏱️",
    "kick":            "👢",
    "ban":             "🔨",
    "unban":           "🔓",
    "mute":            "🔇",
    "auto-timeout":    "⏱️",
    "auto-kick":       "👢",
    "message_deleted": "🗑️",
    "link_removed":    "🔗",
    "reason_edited":   "✏️",
    "appeal_approved": "✅",
    "appeal_denied":   "❌",
    "appeal_info":     "❓",
    "appeal_submitted":"📋",
}

ACTION_COLOR = {
    "warn":            discord.Color.orange(),
    "timeout":         discord.Color.yellow(),
    "kick":            discord.Color.dark_orange(),
    "ban":             discord.Color.red(),
    "unban":           discord.Color.green(),
    "mute":            discord.Color.greyple(),
    "auto-timeout":    discord.Color.yellow(),
    "auto-kick":       discord.Color.dark_orange(),
    "message_deleted": discord.Color.light_grey(),
    "link_removed":    discord.Color.purple(),
    "reason_edited":   discord.Color.blurple(),
    "appeal_approved": discord.Color.green(),
    "appeal_denied":   discord.Color.red(),
    "appeal_info":     discord.Color.blurple(),
    "appeal_submitted":"📋",
}


# ── Mod-log poster ─────────────────────────────────────────────────────────────

async def post_mod_log(
    guild: discord.Guild,
    action: str,
    target: discord.abc.Snowflake,
    moderator: discord.abc.Snowflake,
    reason: str,
    case_id: int,
    duration: str | None = None,
    extra: str | None = None,
):
    channel_id = await db.get_mod_log_channel(guild.id)
    if channel_id is None:
        return
    channel = guild.get_channel(channel_id)
    if not isinstance(channel, discord.TextChannel):
        return

    emoji       = ACTION_EMOJI.get(action, "🔹")
    color       = ACTION_COLOR.get(action, discord.Color.blurple())
    target_user = guild.get_member(target.id) if hasattr(target, "id") else None
    mod_user    = guild.get_member(moderator.id) if hasattr(moderator, "id") else None

    target_str = (f"{target_user.mention} (`{target_user}` / {target_user.id})"
                  if target_user else f"<ID {target.id}>")
    mod_str    = f"{mod_user.mention} (`{mod_user}`)" if mod_user else f"<ID {moderator.id}>"

    embed = discord.Embed(
        title=f"{emoji} {action.replace('_', ' ').title()}",
        color=color,
        timestamp=discord.utils.utcnow(),
    )
    embed.add_field(name="Target",    value=target_str, inline=False)
    embed.add_field(name="Moderator", value=mod_str,    inline=False)
    embed.add_field(name="Reason",    value=reason,     inline=False)
    if duration:
        embed.add_field(name="Duration", value=duration, inline=True)
    if extra:
        embed.add_field(name="Detail", value=extra, inline=False)
    if target_user:
        embed.set_thumbnail(url=target_user.display_avatar.url)
    embed.set_footer(text=f"Case #{case_id}")

    try:
        await channel.send(embed=embed)
    except discord.Forbidden:
        pass


# ── Appeal callbacks (injected into AppealView) ────────────────────────────────

async def _on_appeal_decision(
    interaction: discord.Interaction,
    appeal_id: int,
    action: str,
    reason: str,
):
    """Called when a mod submits the Approve or Deny modal."""
    appeal = await db.get_appeal(appeal_id)
    if not appeal:
        await interaction.response.send_message("❌ Appeal not found.", ephemeral=True)
        return
    if appeal["status"] not in ("pending", "info_requested"):
        await interaction.response.send_message("❌ This appeal has already been decided.", ephemeral=True)
        return

    await interaction.response.defer(ephemeral=True)

    await db.update_appeal(appeal_id, action, interaction.user.id, reason)
    appeal = await db.get_appeal(appeal_id)

    guild = interaction.guild

    # Update embed + disable buttons
    if appeal["message_id"]:
        appeals_ch_id = await db.get_appeals_channel(guild.id)
        appeals_ch    = guild.get_channel(appeals_ch_id) if appeals_ch_id else None
        if isinstance(appeals_ch, discord.TextChannel):
            try:
                msg  = await appeals_ch.fetch_message(int(appeal["message_id"]))
                view = AppealView(appeal_id, _on_appeal_decision, _on_appeal_info)
                view.disable_all()
                await msg.edit(embed=build_appeal_embed(appeal, guild), view=view)
            except (discord.NotFound, discord.Forbidden):
                pass

    # DM the user
    try:
        user = await bot.fetch_user(int(appeal["user_id"]))
        verdict = "✅ approved" if action == "approved" else "❌ denied"
        await user.send(
            f"Your appeal (#{appeal_id}) in **{guild.name}** has been **{verdict}**.\n"
            f"**Reason:** {reason}"
        )
    except discord.Forbidden:
        pass

    # Mod-log
    log_action = f"appeal_{action}"
    case_id = await db.add_log_entry(
        guild.id, int(appeal["user_id"]), interaction.user.id,
        log_action, reason,
    )
    await post_mod_log(
        guild, log_action,
        discord.Object(id=int(appeal["user_id"])),
        interaction.user,
        reason, case_id,
        extra=f"Appeal #{appeal_id}",
    )

    label = STATUS_LABEL.get(action, action)
    await interaction.followup.send(
        f"{label} — Appeal #{appeal_id} has been {action}. The user has been notified.",
        ephemeral=True,
    )


async def _on_appeal_info(
    interaction: discord.Interaction,
    appeal_id: int,
    question: str,
):
    """Called when a mod submits the Need More Info modal."""
    appeal = await db.get_appeal(appeal_id)
    if not appeal:
        await interaction.response.send_message("❌ Appeal not found.", ephemeral=True)
        return
    if appeal["status"] not in ("pending", "info_requested"):
        await interaction.response.send_message("❌ This appeal has already been decided.", ephemeral=True)
        return

    await interaction.response.defer(ephemeral=True)

    await db.update_appeal(appeal_id, "info_requested", interaction.user.id, f"Info requested: {question}")
    appeal = await db.get_appeal(appeal_id)
    guild  = interaction.guild

    # Update embed
    if appeal["message_id"]:
        appeals_ch_id = await db.get_appeals_channel(guild.id)
        appeals_ch    = guild.get_channel(appeals_ch_id) if appeals_ch_id else None
        if isinstance(appeals_ch, discord.TextChannel):
            try:
                msg  = await appeals_ch.fetch_message(int(appeal["message_id"]))
                view = AppealView(appeal_id, _on_appeal_decision, _on_appeal_info)
                await msg.edit(embed=build_appeal_embed(appeal, guild), view=view)
            except (discord.NotFound, discord.Forbidden):
                pass

    # DM user — register session so their reply is captured
    try:
        user = await bot.fetch_user(int(appeal["user_id"]))
        dm_sessions[user.id] = {
            "type":      "info_response",
            "appeal_id": appeal_id,
            "guild_id":  guild.id,
            "question":  question,
        }
        await user.send(
            f"📋 A moderator needs more information about your appeal (#{appeal_id}) in **{guild.name}**:\n\n"
            f"**{question}**\n\n"
            f"Please reply to this message with your response."
        )
    except discord.Forbidden:
        pass

    # Mod-log
    case_id = await db.add_log_entry(
        guild.id, int(appeal["user_id"]), interaction.user.id,
        "appeal_info", f"Info requested for appeal #{appeal_id}: {question}",
    )
    await post_mod_log(
        guild, "appeal_info",
        discord.Object(id=int(appeal["user_id"])),
        interaction.user,
        f"Info requested for appeal #{appeal_id}",
        case_id,
        extra=f"**Question:** {question}",
    )

    await interaction.followup.send(
        f"❓ More info requested for Appeal #{appeal_id}. The user has been DMed.",
        ephemeral=True,
    )


def _make_view(appeal_id: int) -> AppealView:
    return AppealView(appeal_id, _on_appeal_decision, _on_appeal_info)


# ── Internal helpers ───────────────────────────────────────────────────────────

muted_users: set[int] = set()


async def _mute_role(guild: discord.Guild) -> discord.Role:
    role = discord.utils.get(guild.roles, name="Muted")
    if role is None:
        role = await guild.create_role(name="Muted")
        for channel in guild.channels:
            await channel.set_permissions(role, send_messages=False, speak=False)
    return role


async def _do_mute(member: discord.Member, duration: int):
    role = await _mute_role(member.guild)
    await member.add_roles(role, reason="Muted")
    muted_users.add(member.id)
    await asyncio.sleep(duration)
    await member.remove_roles(role, reason="Mute expired")
    muted_users.discard(member.id)


async def _apply_escalation(guild: discord.Guild, member: discord.Member, total: int, send):
    if total == db.AUTO_TIMEOUT_THRESHOLD:
        until = discord.utils.utcnow() + db.AUTO_TIMEOUT_DURATION
        try:
            await member.timeout(until, reason=f"Auto-timeout: {total} warnings")
            case_id = await db.add_log_entry(guild.id, member.id, bot.user.id,
                                             "auto-timeout", f"Reached {total} warnings", "1 hour")
            await post_mod_log(guild, "auto-timeout", member, bot.user,
                               f"Reached {total} warnings", case_id, "1 hour")
            await send(f"⏱️ {member.mention} timed out for 1 hour after reaching {total} warnings.")
        except discord.Forbidden:
            await send("⚠️ Missing permission to timeout this member.")
    elif total >= db.AUTO_KICK_THRESHOLD:
        try:
            await member.kick(reason=f"Auto-kick: {total} warnings")
            case_id = await db.add_log_entry(guild.id, member.id, bot.user.id,
                                             "auto-kick", f"Reached {total} warnings")
            await post_mod_log(guild, "auto-kick", member, bot.user,
                               f"Reached {total} warnings", case_id)
            await send(f"👢 {member.mention} auto-kicked after reaching {total} warnings.")
        except discord.Forbidden:
            await send("⚠️ Missing permission to kick this member.")


# ── Embed builders ─────────────────────────────────────────────────────────────

def _case_embed(case: dict, guild: discord.Guild, title_prefix: str = "") -> discord.Embed:
    action      = case["action"]
    color       = ACTION_COLOR.get(action, discord.Color.blurple())
    target_user = guild.get_member(int(case["user_id"]))
    mod_user    = guild.get_member(int(case["moderator_id"]))
    target_str  = (f"{target_user.mention} (`{target_user}` / {target_user.id})"
                   if target_user else f"<ID {case['user_id']}>")
    mod_str     = f"{mod_user.mention} (`{mod_user}`)" if mod_user else f"<ID {case['moderator_id']}>"

    embed = discord.Embed(
        title=f"{title_prefix}{ACTION_EMOJI.get(action,'🔹')} Case #{case['id']} — {action.replace('_',' ').title()}",
        color=color,
    )
    embed.add_field(name="Target",    value=target_str,    inline=False)
    embed.add_field(name="Moderator", value=mod_str,       inline=False)
    embed.add_field(name="Reason",    value=case["reason"], inline=False)
    if case["duration"]:
        embed.add_field(name="Duration", value=case["duration"], inline=True)
    embed.add_field(name="Timestamp", value=case["timestamp"][:19].replace("T", " ") + " UTC", inline=False)
    if target_user:
        embed.set_thumbnail(url=target_user.display_avatar.url)
    return embed


def _warnings_embed(member: discord.Member, records: list[dict], guild: discord.Guild) -> discord.Embed:
    embed = discord.Embed(title=f"Warnings — {member.display_name}", color=discord.Color.orange())
    embed.set_thumbnail(url=member.display_avatar.url)
    for i, w in enumerate(records, 1):
        mod = guild.get_member(int(w["moderator_id"]))
        ts  = w["timestamp"][:19].replace("T", " ")
        embed.add_field(
            name=f"#{i} — {ts} UTC",
            value=f"**Reason:** {w['reason']}\n**Moderator:** {mod.display_name if mod else w['moderator_id']}",
            inline=False,
        )
    embed.set_footer(text=f"Total: {len(records)} warning(s)")
    return embed


def _history_embed(member: discord.Member, records: list[dict], guild: discord.Guild) -> discord.Embed:
    embed = discord.Embed(
        title=f"Moderation History — {member.display_name}",
        description=f"Showing last {len(records)} action(s) · Most recent first",
        color=discord.Color.blurple(),
    )
    embed.set_thumbnail(url=member.display_avatar.url)
    for entry in records:
        emoji = ACTION_EMOJI.get(entry["action"], "🔹")
        mod   = guild.get_member(int(entry["moderator_id"]))
        ts    = entry["timestamp"][:19].replace("T", " ")
        value = f"**Reason:** {entry['reason']}\n**Moderator:** {mod.display_name if mod else entry['moderator_id']}"
        if entry["duration"]:
            value += f"\n**Duration:** {entry['duration']}"
        embed.add_field(
            name=f"{emoji} {entry['action'].upper()} — {ts} UTC (Case #{entry['id']})",
            value=value, inline=False,
        )
    embed.set_footer(text=f"User ID: {member.id}")
    return embed


def _modstats_embed(records: list[dict], guild: discord.Guild) -> discord.Embed:
    embed = discord.Embed(
        title="🛡️ Moderator Action Stats",
        description=f"All-time actions logged in **{guild.name}**",
        color=discord.Color.green(),
    )
    if not records:
        embed.description = "No moderation actions have been logged yet."
        return embed
    for rank, entry in enumerate(records[:10], 1):
        mod = guild.get_member(int(entry["moderator_id"]))
        mod_name = mod.display_name if mod else f"ID {entry['moderator_id']}"
        breakdown = "  ".join(
            f"{ACTION_EMOJI.get(act,'🔹')} {act}: **{cnt}**"
            for act, cnt in sorted(entry["breakdown"].items())
        )
        embed.add_field(name=f"#{rank} {mod_name} — {entry['total']} total",
                        value=breakdown or "—", inline=False)
    embed.set_footer(text=f"Top {min(len(records), 10)} moderators shown")
    return embed


# ── DM appeal submission helper ────────────────────────────────────────────────

async def _submit_appeal(user: discord.User, guild: discord.Guild, reason: str):
    """Validate and post an appeal for a user to a specific guild."""
    # Duplicate check
    existing = await db.get_active_appeal(guild.id, user.id)
    if existing:
        await user.send(
            f"⚠️ You already have an open appeal (#{existing['id']}) in **{guild.name}**. "
            f"Please wait for a decision before submitting another."
        )
        return

    appeal_id   = await db.create_appeal(guild.id, user.id, reason)
    channel_id  = await db.get_appeals_channel(guild.id)
    channel     = guild.get_channel(channel_id) if channel_id else None

    if not isinstance(channel, discord.TextChannel):
        await user.send("⚠️ This server's appeals channel is misconfigured. Please contact a moderator directly.")
        return

    appeal = await db.get_appeal(appeal_id)
    view   = _make_view(appeal_id)
    bot.add_view(view)

    try:
        msg = await channel.send(embed=build_appeal_embed(appeal, guild), view=view)
        await db.set_appeal_message(appeal_id, msg.id)
    except discord.Forbidden:
        await user.send("⚠️ The bot cannot post to the appeals channel. Please contact a moderator directly.")
        return

    # Confirm to user
    await user.send(
        f"✅ Your appeal (#{appeal_id}) has been submitted to **{guild.name}**. "
        f"You will be notified when a decision is made."
    )

    # Mod-log
    case_id = await db.add_log_entry(guild.id, user.id, user.id, "appeal_submitted", reason)
    await post_mod_log(
        guild, "appeal_submitted",
        discord.Object(id=user.id),
        discord.Object(id=user.id),
        reason, case_id,
        extra=f"Appeal #{appeal_id} submitted via DM",
    )


# ── Events ─────────────────────────────────────────────────────────────────────

@bot.event
async def on_ready():
    await db.init_db()

    # Re-register persistent views for all open appeals
    pending = await db.get_pending_appeals()
    for row in pending:
        bot.add_view(_make_view(row["id"]))

    await bot.tree.sync()
    print(f"Logged in as {bot.user} (ID: {bot.user.id})")
    print(f"Re-registered {len(pending)} pending appeal view(s).")
    print("Slash commands synced. Bot is ready.")


@bot.event
async def on_message(message: discord.Message):
    if message.author.bot:
        return

    # ── DM handler ──────────────────────────────────────────────────────────
    if isinstance(message.channel, discord.DMChannel):
        user    = message.author
        content = message.content.strip()
        session = dm_sessions.get(user.id)

        # --- Respond to "Need More Info" request ---
        if session and session["type"] == "info_response":
            appeal  = await db.get_appeal(session["appeal_id"])
            guild   = bot.get_guild(session["guild_id"])

            if appeal and guild:
                # Post the user's response in #appeals as a follow-up
                ch_id   = await db.get_appeals_channel(guild.id)
                channel = guild.get_channel(ch_id) if ch_id else None
                if isinstance(channel, discord.TextChannel):
                    embed = discord.Embed(
                        title=f"💬 Additional Info — Appeal #{session['appeal_id']}",
                        description=content,
                        color=discord.Color.blurple(),
                    )
                    embed.set_author(name=str(user), icon_url=user.display_avatar.url)
                    embed.set_footer(text=f"In response to: {session['question'][:100]}")
                    try:
                        await channel.send(embed=embed)
                    except discord.Forbidden:
                        pass

                await user.send("✅ Your response has been forwarded to the moderators.")

            dm_sessions.pop(user.id, None)
            return

        # --- Guild selection (step 2 of multi-guild flow) ---
        if session and session["type"] == "guild_select":
            guilds = session["guilds"]
            if content.isdigit():
                idx = int(content) - 1
                if 0 <= idx < len(guilds):
                    guild_id, _ = guilds[idx]
                    guild = bot.get_guild(guild_id)
                    if guild:
                        dm_sessions.pop(user.id, None)
                        await _submit_appeal(user, guild, session["reason"])
                        return
            await user.send(f"❌ Invalid selection. Please reply with a number between 1 and {len(guilds)}.")
            return

        # --- New appeal submission ---
        if content.lower().startswith("!appeal"):
            reason = content[7:].strip()
            if not reason:
                await user.send(
                    "**Appeal Submission**\n"
                    "Usage: `!appeal <your reason>`\n"
                    "Example: `!appeal I was banned unfairly because I was joking around.`"
                )
                return

            # Find guilds with appeals channels configured
            guild_ids = await db.get_all_appeals_guild_ids()
            guilds = [
                (gid, bot.get_guild(gid).name)
                for gid in guild_ids
                if bot.get_guild(gid) is not None
            ]

            if not guilds:
                await user.send("⚠️ No servers with appeals configured were found.")
                return

            if len(guilds) == 1:
                guild = bot.get_guild(guilds[0][0])
                await _submit_appeal(user, guild, reason)
            else:
                # Ask user to pick
                listing = "\n".join(f"`{i+1}.` {name}" for i, (_, name) in enumerate(guilds))
                dm_sessions[user.id] = {"type": "guild_select", "guilds": guilds, "reason": reason}
                await user.send(
                    f"**Which server are you appealing to?**\nReply with the number:\n{listing}"
                )
        return  # all other DMs are ignored

    # ── Guild message spam check ─────────────────────────────────────────────
    if not message.guild:
        return

    result = spam.check(message.author.id, message.content)
    if result.is_spam:
        action = "link_removed" if "links are not allowed" in result.reason else "message_deleted"
        try:
            await message.delete()
        except discord.NotFound:
            pass
        if message.author.id not in muted_users:
            await message.channel.send(
                f"🚫 {message.author.mention} {result.reason} — muted for {MUTE_DURATION}s.",
                delete_after=10,
            )
            case_id = await db.add_log_entry(
                message.guild.id, message.author.id, bot.user.id, action, result.reason,
            )
            await post_mod_log(
                message.guild, action, message.author, bot.user, result.reason, case_id,
                extra=f"Deleted content: `{message.content[:200]}`" if message.content else None,
            )
            asyncio.create_task(_do_mute(message.author, MUTE_DURATION))
        return

    await bot.process_commands(message)


# ── Prefix commands ────────────────────────────────────────────────────────────

@bot.command(name="ping")
async def ping(ctx: commands.Context):
    await ctx.send(f"Pong! 🏓 {round(bot.latency * 1000)}ms")


@bot.command(name="setmodlog")
@commands.has_permissions(administrator=True)
async def prefix_setmodlog(ctx: commands.Context, channel: discord.TextChannel):
    await db.set_mod_log_channel(ctx.guild.id, channel.id)
    await ctx.send(f"✅ Mod-log channel set to {channel.mention}.")


@bot.command(name="setappeals")
@commands.has_permissions(administrator=True)
async def prefix_setappeals(ctx: commands.Context, channel: discord.TextChannel):
    await db.set_appeals_channel(ctx.guild.id, channel.id)
    await ctx.send(
        f"✅ Appeals channel set to {channel.mention}. "
        f"Users can now DM the bot with `!appeal <reason>` to submit appeals."
    )


@bot.command(name="warn")
@commands.has_permissions(manage_messages=True)
async def prefix_warn(ctx: commands.Context, member: discord.Member, *, reason: str = "No reason provided"):
    total, case_id = await db.add_warning(ctx.guild.id, member.id, ctx.author.id, reason)
    await ctx.send(f"⚠️ {member.mention} warned. Reason: **{reason}** | Total: **{total}** | Case: **#{case_id}**")
    try:
        await member.send(f"You were warned in **{ctx.guild.name}**.\nReason: {reason}\nTotal: {total}\nCase: #{case_id}")
    except discord.Forbidden:
        pass
    await post_mod_log(ctx.guild, "warn", member, ctx.author, reason, case_id)
    await _apply_escalation(ctx.guild, member, total, ctx.send)


@bot.command(name="warnings")
@commands.has_permissions(manage_messages=True)
async def prefix_warnings(ctx: commands.Context, member: discord.Member):
    records = await db.get_warnings(ctx.guild.id, member.id)
    if not records:
        await ctx.send(f"{member.mention} has no warnings.")
        return
    await ctx.send(embed=_warnings_embed(member, records, ctx.guild))


@bot.command(name="clearwarnings")
@commands.has_permissions(manage_guild=True)
async def prefix_clearwarnings(ctx: commands.Context, member: discord.Member):
    removed = await db.clear_warnings(ctx.guild.id, member.id)
    await ctx.send(f"🗑️ Cleared **{removed}** warning(s) for {member.mention}.")


@bot.command(name="history")
@commands.has_permissions(manage_messages=True)
async def prefix_history(ctx: commands.Context, member: discord.Member):
    records = await db.get_history(ctx.guild.id, member.id)
    if not records:
        await ctx.send(f"No moderation history for {member.mention}.")
        return
    await ctx.send(embed=_history_embed(member, records, ctx.guild))


@bot.command(name="modstats")
@commands.has_permissions(manage_messages=True)
async def prefix_modstats(ctx: commands.Context):
    records = await db.get_mod_stats(ctx.guild.id)
    await ctx.send(embed=_modstats_embed(records, ctx.guild))


@bot.command(name="clear")
@commands.has_permissions(manage_messages=True)
async def prefix_clear(ctx: commands.Context, amount: int = 5):
    if not 1 <= amount <= 100:
        await ctx.send("Amount must be between 1 and 100.", delete_after=5)
        return
    deleted = await ctx.channel.purge(limit=amount + 1)
    await ctx.send(f"Deleted {len(deleted) - 1} messages.", delete_after=5)


@bot.command(name="kick")
@commands.has_permissions(kick_members=True)
async def prefix_kick(ctx: commands.Context, member: discord.Member, *, reason: str = "No reason provided"):
    await member.kick(reason=reason)
    case_id = await db.add_log_entry(ctx.guild.id, member.id, ctx.author.id, "kick", reason)
    await post_mod_log(ctx.guild, "kick", member, ctx.author, reason, case_id)
    await ctx.send(f"👢 Kicked {member.mention}. Reason: {reason} | Case: **#{case_id}**")


@bot.command(name="ban")
@commands.has_permissions(ban_members=True)
async def prefix_ban(ctx: commands.Context, member: discord.Member, *, reason: str = "No reason provided"):
    await member.ban(reason=reason)
    case_id = await db.add_log_entry(ctx.guild.id, member.id, ctx.author.id, "ban", reason)
    await post_mod_log(ctx.guild, "ban", member, ctx.author, reason, case_id)
    await ctx.send(f"🔨 Banned {member.mention}. Reason: {reason} | Case: **#{case_id}**")


@bot.command(name="unban")
@commands.has_permissions(ban_members=True)
async def prefix_unban(ctx: commands.Context, *, username: str):
    async for ban_entry in ctx.guild.bans():
        if str(ban_entry.user) == username:
            await ctx.guild.unban(ban_entry.user)
            case_id = await db.add_log_entry(ctx.guild.id, ban_entry.user.id, ctx.author.id, "unban", "Manual unban")
            await post_mod_log(ctx.guild, "unban", ban_entry.user, ctx.author, "Manual unban", case_id)
            await ctx.send(f"🔓 Unbanned {ban_entry.user.mention}. | Case: **#{case_id}**")
            return
    await ctx.send(f"No banned user found matching `{username}`.")


@bot.command(name="mute")
@commands.has_permissions(manage_roles=True)
async def prefix_mute(ctx: commands.Context, member: discord.Member, duration: int = MUTE_DURATION, *, reason: str = "No reason provided"):
    if member.id in muted_users:
        await ctx.send(f"{member.mention} is already muted.")
        return
    case_id = await db.add_log_entry(ctx.guild.id, member.id, ctx.author.id, "mute", reason, f"{duration}s")
    await post_mod_log(ctx.guild, "mute", member, ctx.author, reason, case_id, f"{duration}s")
    await ctx.send(f"🔇 Muting {member.mention} for {duration}s. Reason: {reason} | Case: **#{case_id}**")
    asyncio.create_task(_do_mute(member, duration))


@bot.command(name="timeout")
@commands.has_permissions(moderate_members=True)
async def prefix_timeout(ctx: commands.Context, member: discord.Member, minutes: int = 60, *, reason: str = "No reason provided"):
    until = discord.utils.utcnow() + datetime.timedelta(minutes=minutes)
    await member.timeout(until, reason=reason)
    case_id = await db.add_log_entry(ctx.guild.id, member.id, ctx.author.id, "timeout", reason, f"{minutes}m")
    await post_mod_log(ctx.guild, "timeout", member, ctx.author, reason, case_id, f"{minutes}m")
    await ctx.send(f"⏱️ Timed out {member.mention} for {minutes}m. Reason: {reason} | Case: **#{case_id}**")


# ── Slash commands ─────────────────────────────────────────────────────────────

@bot.tree.command(name="setmodlog", description="Set the channel where mod actions are logged (Admin only)")
@app_commands.describe(channel="The text channel to use as the mod log")
@app_commands.checks.has_permissions(administrator=True)
async def slash_setmodlog(interaction: discord.Interaction, channel: discord.TextChannel):
    await db.set_mod_log_channel(interaction.guild_id, channel.id)
    await interaction.response.send_message(f"✅ Mod-log channel set to {channel.mention}.", ephemeral=True)


@bot.tree.command(name="setappeals", description="Set the channel where appeals are posted (Admin only)")
@app_commands.describe(channel="The text channel to use for appeals")
@app_commands.checks.has_permissions(administrator=True)
async def slash_setappeals(interaction: discord.Interaction, channel: discord.TextChannel):
    await db.set_appeals_channel(interaction.guild_id, channel.id)
    await interaction.response.send_message(
        f"✅ Appeals channel set to {channel.mention}. Users can DM the bot with `!appeal <reason>`.",
        ephemeral=True,
    )


@bot.tree.command(name="warn", description="Warn a member and log it to the database")
@app_commands.describe(member="The member to warn", reason="Reason for the warning")
@app_commands.checks.has_permissions(manage_messages=True)
async def slash_warn(interaction: discord.Interaction, member: discord.Member, reason: str = "No reason provided"):
    await interaction.response.defer()
    total, case_id = await db.add_warning(interaction.guild_id, member.id, interaction.user.id, reason)
    await interaction.followup.send(
        f"⚠️ {member.mention} warned. Reason: **{reason}** | Total: **{total}** | Case: **#{case_id}**"
    )
    try:
        await member.send(f"You were warned in **{interaction.guild.name}**.\nReason: {reason}\nTotal: {total}\nCase: #{case_id}")
    except discord.Forbidden:
        pass
    await post_mod_log(interaction.guild, "warn", member, interaction.user, reason, case_id)
    await _apply_escalation(interaction.guild, member, total, interaction.followup.send)


@bot.tree.command(name="history", description="Show a member's full moderation history")
@app_commands.describe(member="The member to look up")
@app_commands.checks.has_permissions(manage_messages=True)
async def slash_history(interaction: discord.Interaction, member: discord.Member):
    await interaction.response.defer(ephemeral=True)
    records = await db.get_history(interaction.guild_id, member.id)
    if not records:
        await interaction.followup.send(f"No moderation history for {member.mention}.", ephemeral=True)
        return
    await interaction.followup.send(embed=_history_embed(member, records, interaction.guild), ephemeral=True)


@bot.tree.command(name="modstats", description="Show a leaderboard of moderator actions")
@app_commands.checks.has_permissions(manage_messages=True)
async def slash_modstats(interaction: discord.Interaction):
    await interaction.response.defer(ephemeral=True)
    records = await db.get_mod_stats(interaction.guild_id)
    await interaction.followup.send(embed=_modstats_embed(records, interaction.guild), ephemeral=True)


@bot.tree.command(name="case", description="Look up or edit a moderation case by ID")
@app_commands.describe(
    case_id="The case number to look up",
    new_reason="Provide this to edit the case reason (leave blank to view only)",
)
@app_commands.checks.has_permissions(manage_messages=True)
async def slash_case(interaction: discord.Interaction, case_id: int, new_reason: str | None = None):
    await interaction.response.defer(ephemeral=True)
    case = await db.get_case(interaction.guild_id, case_id)
    if case is None:
        await interaction.followup.send(f"❌ Case **#{case_id}** not found in this server.", ephemeral=True)
        return

    if new_reason is None:
        await interaction.followup.send(embed=_case_embed(case, interaction.guild), ephemeral=True)
        return

    old_reason = case["reason"]
    updated = await db.update_case_reason(interaction.guild_id, case_id, new_reason)
    if not updated:
        await interaction.followup.send("❌ Failed to update the case reason.", ephemeral=True)
        return

    case["reason"] = new_reason
    embed = _case_embed(case, interaction.guild, title_prefix="✏️ Reason Updated — ")
    embed.add_field(name="Previous Reason", value=old_reason, inline=False)
    await interaction.followup.send(embed=embed, ephemeral=True)

    edit_log_id = await db.add_log_entry(
        interaction.guild_id, int(case["user_id"]), interaction.user.id,
        "reason_edited", f"Case #{case_id} reason changed to: {new_reason}",
    )
    await post_mod_log(
        interaction.guild, "reason_edited",
        discord.Object(id=int(case["user_id"])),
        interaction.user,
        f"Case #{case_id} — reason updated",
        edit_log_id,
        extra=f"**Before:** {old_reason}\n**After:** {new_reason}",
    )


# ── Error handlers ─────────────────────────────────────────────────────────────

@bot.event
async def on_command_error(ctx: commands.Context, error: commands.CommandError):
    if isinstance(error, commands.MissingPermissions):
        await ctx.send("❌ You don't have permission to use that command.", delete_after=5)
    elif isinstance(error, commands.MemberNotFound):
        await ctx.send("❌ Member not found.", delete_after=5)
    elif isinstance(error, commands.MissingRequiredArgument):
        await ctx.send(f"❌ Missing argument: `{error.param.name}`.", delete_after=5)
    else:
        await ctx.send(f"❌ {error}", delete_after=10)


@bot.tree.error
async def on_tree_error(interaction: discord.Interaction, error: app_commands.AppCommandError):
    msg = ("❌ You don't have permission to use this command."
           if isinstance(error, app_commands.MissingPermissions) else f"❌ {error}")
    if interaction.response.is_done():
        await interaction.followup.send(msg, ephemeral=True)
    else:
        await interaction.response.send_message(msg, ephemeral=True)


# ── Entry point ────────────────────────────────────────────────────────────────

if __name__ == "__main__":
    if not TOKEN:
        raise ValueError("DISCORD_TOKEN is not set. Add it to a .env file or as an environment secret.")
    bot.run(TOKEN)
