"""
Appeal UI layer: persistent View, modals, and DM session management.
Import build_appeal_embed, AppealView, and handle_dm from here.
"""
import discord
import db

# ── Status display ─────────────────────────────────────────────────────────────

STATUS_LABEL = {
    "pending":        "⏳ Pending",
    "info_requested": "❓ Awaiting More Info",
    "approved":       "✅ Approved",
    "denied":         "❌ Denied",
}

STATUS_COLOR = {
    "pending":        discord.Color.yellow(),
    "info_requested": discord.Color.blurple(),
    "approved":       discord.Color.green(),
    "denied":         discord.Color.red(),
}


def build_appeal_embed(appeal: dict, guild: discord.Guild) -> discord.Embed:
    status  = appeal["status"]
    user    = guild.get_member(int(appeal["user_id"]))
    user_str = f"{user.mention} (`{user}` / {user.id})" if user else f"<ID {appeal['user_id']}>"

    embed = discord.Embed(
        title=f"📋 Appeal #{appeal['id']}",
        description=appeal["reason"],
        color=STATUS_COLOR.get(status, discord.Color.greyple()),
        timestamp=discord.utils.utcnow(),
    )
    embed.add_field(name="User",   value=user_str, inline=False)
    embed.add_field(name="Status", value=STATUS_LABEL.get(status, status), inline=True)
    embed.add_field(name="Submitted", value=appeal["created_at"][:19].replace("T", " ") + " UTC", inline=True)

    if appeal.get("moderator_id"):
        mod = guild.get_member(int(appeal["moderator_id"]))
        mod_str = f"{mod.mention} (`{mod}`)" if mod else f"<ID {appeal['moderator_id']}>"
        embed.add_field(name="Decided By", value=mod_str, inline=False)

    if appeal.get("decision_reason"):
        embed.add_field(name="Decision Reason", value=appeal["decision_reason"], inline=False)

    if appeal.get("decided_at"):
        embed.add_field(name="Decided At", value=appeal["decided_at"][:19].replace("T", " ") + " UTC", inline=True)

    if user:
        embed.set_thumbnail(url=user.display_avatar.url)

    embed.set_footer(text=f"Appeal #{appeal['id']} · User ID: {appeal['user_id']}")
    return embed


# ── Modals ─────────────────────────────────────────────────────────────────────

class DecisionModal(discord.ui.Modal):
    def __init__(self, appeal_id: int, action: str, on_submit_callback):
        label = "Approve" if action == "approved" else "Deny"
        super().__init__(title=f"{label} Appeal #{appeal_id}")
        self.appeal_id        = appeal_id
        self.action           = action
        self._submit_callback = on_submit_callback

        self.reason_input = discord.ui.TextInput(
            label="Decision Reason",
            style=discord.TextStyle.paragraph,
            placeholder="Provide a reason for your decision...",
            required=True,
            max_length=1000,
        )
        self.add_item(self.reason_input)

    async def on_submit(self, interaction: discord.Interaction):
        await self._submit_callback(interaction, self.appeal_id, self.action, self.reason_input.value)


class InfoModal(discord.ui.Modal, title="Request More Information"):
    def __init__(self, appeal_id: int, on_submit_callback):
        super().__init__(title=f"Request Info — Appeal #{appeal_id}")
        self.appeal_id        = appeal_id
        self._submit_callback = on_submit_callback

        self.question_input = discord.ui.TextInput(
            label="What information do you need?",
            style=discord.TextStyle.paragraph,
            placeholder="Ask the user for specific context or evidence...",
            required=True,
            max_length=500,
        )
        self.add_item(self.question_input)

    async def on_submit(self, interaction: discord.Interaction):
        await self._submit_callback(interaction, self.appeal_id, self.question_input.value)


# ── Persistent AppealView ──────────────────────────────────────────────────────

class AppealView(discord.ui.View):
    """
    Persistent button row attached to each appeal embed.
    Callbacks are injected at construction to avoid circular imports.
    """

    def __init__(self, appeal_id: int, on_decision, on_info):
        super().__init__(timeout=None)
        self.appeal_id   = appeal_id
        self._on_decision = on_decision
        self._on_info     = on_info

        approve_btn = discord.ui.Button(
            label="✅ Approve",
            style=discord.ButtonStyle.green,
            custom_id=f"appeal:approve:{appeal_id}",
        )
        approve_btn.callback = self._approve_callback
        self.add_item(approve_btn)

        deny_btn = discord.ui.Button(
            label="❌ Deny",
            style=discord.ButtonStyle.red,
            custom_id=f"appeal:deny:{appeal_id}",
        )
        deny_btn.callback = self._deny_callback
        self.add_item(deny_btn)

        info_btn = discord.ui.Button(
            label="❓ Need More Info",
            style=discord.ButtonStyle.grey,
            custom_id=f"appeal:info:{appeal_id}",
        )
        info_btn.callback = self._info_callback
        self.add_item(info_btn)

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if not interaction.user.guild_permissions.manage_messages:
            await interaction.response.send_message(
                "❌ Only moderators can act on appeals.", ephemeral=True
            )
            return False
        return True

    async def _approve_callback(self, interaction: discord.Interaction):
        modal = DecisionModal(self.appeal_id, "approved", self._on_decision)
        await interaction.response.send_modal(modal)

    async def _deny_callback(self, interaction: discord.Interaction):
        modal = DecisionModal(self.appeal_id, "denied", self._on_decision)
        await interaction.response.send_modal(modal)

    async def _info_callback(self, interaction: discord.Interaction):
        modal = InfoModal(self.appeal_id, self._on_info)
        await interaction.response.send_modal(modal)

    def disable_all(self):
        for item in self.children:
            if isinstance(item, discord.ui.Button):
                item.disabled = True


# ── DM session state ───────────────────────────────────────────────────────────
# user_id → session dict
# Session types:
#   {"type": "guild_select",  "guilds": [(guild_id, name), ...], "reason": str}
#   {"type": "info_response", "appeal_id": int, "guild_id": int, "question": str}

dm_sessions: dict[int, dict] = {}
