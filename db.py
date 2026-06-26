import aiosqlite
import datetime
from collections import defaultdict

DB_PATH = "warnings.db"

AUTO_TIMEOUT_THRESHOLD = 3
AUTO_TIMEOUT_DURATION  = datetime.timedelta(hours=1)
AUTO_KICK_THRESHOLD    = 5


async def init_db():
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("""
            CREATE TABLE IF NOT EXISTS warnings (
                id           INTEGER PRIMARY KEY AUTOINCREMENT,
                guild_id     TEXT NOT NULL,
                user_id      TEXT NOT NULL,
                moderator_id TEXT NOT NULL,
                reason       TEXT NOT NULL,
                timestamp    TEXT NOT NULL
            )
        """)
        await db.execute("""
            CREATE TABLE IF NOT EXISTS moderation_log (
                id           INTEGER PRIMARY KEY AUTOINCREMENT,
                guild_id     TEXT NOT NULL,
                user_id      TEXT NOT NULL,
                moderator_id TEXT NOT NULL,
                action       TEXT NOT NULL,
                reason       TEXT NOT NULL,
                duration     TEXT,
                timestamp    TEXT NOT NULL
            )
        """)
        await db.execute("""
            CREATE TABLE IF NOT EXISTS mod_log_config (
                guild_id   TEXT PRIMARY KEY,
                channel_id TEXT NOT NULL
            )
        """)
        await db.execute("""
            CREATE TABLE IF NOT EXISTS appeals_config (
                guild_id   TEXT PRIMARY KEY,
                channel_id TEXT NOT NULL
            )
        """)
        await db.execute("""
            CREATE TABLE IF NOT EXISTS appeals (
                id              INTEGER PRIMARY KEY AUTOINCREMENT,
                guild_id        TEXT NOT NULL,
                user_id         TEXT NOT NULL,
                reason          TEXT NOT NULL,
                status          TEXT NOT NULL DEFAULT 'pending',
                moderator_id    TEXT,
                decision_reason TEXT,
                message_id      TEXT,
                created_at      TEXT NOT NULL,
                decided_at      TEXT
            )
        """)
        await db.commit()


# ── Warnings ───────────────────────────────────────────────────────────────────

async def add_warning(guild_id: int, user_id: int, moderator_id: int, reason: str) -> tuple[int, int]:
    """Returns (warning_count, case_id)."""
    now = datetime.datetime.utcnow().isoformat()
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            "INSERT INTO warnings (guild_id, user_id, moderator_id, reason, timestamp) VALUES (?, ?, ?, ?, ?)",
            (str(guild_id), str(user_id), str(moderator_id), reason, now),
        )
        await db.commit()
        async with db.execute(
            "SELECT COUNT(*) FROM warnings WHERE guild_id = ? AND user_id = ?",
            (str(guild_id), str(user_id)),
        ) as cursor:
            row   = await cursor.fetchone()
            count = row[0]
    case_id = await add_log_entry(guild_id, user_id, moderator_id, "warn", reason)
    return count, case_id


async def get_warnings(guild_id: int, user_id: int) -> list[dict]:
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute(
            "SELECT id, moderator_id, reason, timestamp FROM warnings "
            "WHERE guild_id = ? AND user_id = ? ORDER BY timestamp ASC",
            (str(guild_id), str(user_id)),
        ) as cursor:
            rows = await cursor.fetchall()
    return [{"id": r[0], "moderator_id": r[1], "reason": r[2], "timestamp": r[3]} for r in rows]


async def clear_warnings(guild_id: int, user_id: int) -> int:
    async with aiosqlite.connect(DB_PATH) as db:
        cursor = await db.execute(
            "DELETE FROM warnings WHERE guild_id = ? AND user_id = ?",
            (str(guild_id), str(user_id)),
        )
        await db.commit()
        return cursor.rowcount


# ── Moderation log ─────────────────────────────────────────────────────────────

async def add_log_entry(
    guild_id: int,
    user_id: int,
    moderator_id: int,
    action: str,
    reason: str,
    duration: str | None = None,
) -> int:
    now = datetime.datetime.utcnow().isoformat()
    async with aiosqlite.connect(DB_PATH) as db:
        cursor = await db.execute(
            "INSERT INTO moderation_log (guild_id, user_id, moderator_id, action, reason, duration, timestamp) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (str(guild_id), str(user_id), str(moderator_id), action, reason, duration, now),
        )
        await db.commit()
        return cursor.lastrowid


async def get_history(guild_id: int, user_id: int, limit: int = 20) -> list[dict]:
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute(
            "SELECT id, moderator_id, action, reason, duration, timestamp FROM moderation_log "
            "WHERE guild_id = ? AND user_id = ? ORDER BY timestamp DESC LIMIT ?",
            (str(guild_id), str(user_id), limit),
        ) as cursor:
            rows = await cursor.fetchall()
    return [
        {"id": r[0], "moderator_id": r[1], "action": r[2], "reason": r[3], "duration": r[4], "timestamp": r[5]}
        for r in rows
    ]


async def get_case(guild_id: int, case_id: int) -> dict | None:
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute(
            "SELECT id, guild_id, user_id, moderator_id, action, reason, duration, timestamp "
            "FROM moderation_log WHERE id = ? AND guild_id = ?",
            (case_id, str(guild_id)),
        ) as cursor:
            row = await cursor.fetchone()
    if row is None:
        return None
    return {"id": row[0], "guild_id": row[1], "user_id": row[2], "moderator_id": row[3],
            "action": row[4], "reason": row[5], "duration": row[6], "timestamp": row[7]}


async def update_case_reason(guild_id: int, case_id: int, new_reason: str) -> bool:
    async with aiosqlite.connect(DB_PATH) as db:
        cursor = await db.execute(
            "UPDATE moderation_log SET reason = ? WHERE id = ? AND guild_id = ?",
            (new_reason, case_id, str(guild_id)),
        )
        await db.commit()
        return cursor.rowcount > 0


async def get_mod_stats(guild_id: int) -> list[dict]:
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute(
            "SELECT moderator_id, action, COUNT(*) as cnt FROM moderation_log "
            "WHERE guild_id = ? GROUP BY moderator_id, action",
            (str(guild_id),),
        ) as cursor:
            rows = await cursor.fetchall()
    aggregated: dict[str, dict] = defaultdict(lambda: {"total": 0, "breakdown": defaultdict(int)})
    for mod_id, action, cnt in rows:
        aggregated[mod_id]["total"] += cnt
        aggregated[mod_id]["breakdown"][action] += cnt
    result = [
        {"moderator_id": mid, "total": data["total"], "breakdown": dict(data["breakdown"])}
        for mid, data in aggregated.items()
    ]
    result.sort(key=lambda x: x["total"], reverse=True)
    return result


# ── Mod-log channel config ─────────────────────────────────────────────────────

async def set_mod_log_channel(guild_id: int, channel_id: int):
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            "INSERT INTO mod_log_config (guild_id, channel_id) VALUES (?, ?) "
            "ON CONFLICT(guild_id) DO UPDATE SET channel_id = excluded.channel_id",
            (str(guild_id), str(channel_id)),
        )
        await db.commit()


async def get_mod_log_channel(guild_id: int) -> int | None:
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute(
            "SELECT channel_id FROM mod_log_config WHERE guild_id = ?", (str(guild_id),)
        ) as cursor:
            row = await cursor.fetchone()
    return int(row[0]) if row else None


# ── Appeals config ─────────────────────────────────────────────────────────────

async def set_appeals_channel(guild_id: int, channel_id: int):
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            "INSERT INTO appeals_config (guild_id, channel_id) VALUES (?, ?) "
            "ON CONFLICT(guild_id) DO UPDATE SET channel_id = excluded.channel_id",
            (str(guild_id), str(channel_id)),
        )
        await db.commit()


async def get_appeals_channel(guild_id: int) -> int | None:
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute(
            "SELECT channel_id FROM appeals_config WHERE guild_id = ?", (str(guild_id),)
        ) as cursor:
            row = await cursor.fetchone()
    return int(row[0]) if row else None


async def get_all_appeals_guild_ids() -> list[int]:
    """Return all guild IDs that have an appeals channel configured."""
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute("SELECT guild_id FROM appeals_config") as cursor:
            rows = await cursor.fetchall()
    return [int(r[0]) for r in rows]


# ── Appeals ────────────────────────────────────────────────────────────────────

async def create_appeal(guild_id: int, user_id: int, reason: str) -> int:
    now = datetime.datetime.utcnow().isoformat()
    async with aiosqlite.connect(DB_PATH) as db:
        cursor = await db.execute(
            "INSERT INTO appeals (guild_id, user_id, reason, status, created_at) VALUES (?, ?, ?, 'pending', ?)",
            (str(guild_id), str(user_id), reason, now),
        )
        await db.commit()
        return cursor.lastrowid


async def set_appeal_message(appeal_id: int, message_id: int):
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            "UPDATE appeals SET message_id = ? WHERE id = ?", (str(message_id), appeal_id)
        )
        await db.commit()


async def get_active_appeal(guild_id: int, user_id: int) -> dict | None:
    """Return an open appeal for this user in this guild, or None."""
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute(
            "SELECT id, status FROM appeals WHERE guild_id = ? AND user_id = ? "
            "AND status IN ('pending', 'info_requested') LIMIT 1",
            (str(guild_id), str(user_id)),
        ) as cursor:
            row = await cursor.fetchone()
    return {"id": row[0], "status": row[1]} if row else None


async def get_appeal(appeal_id: int) -> dict | None:
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute(
            "SELECT id, guild_id, user_id, reason, status, moderator_id, decision_reason, "
            "message_id, created_at, decided_at FROM appeals WHERE id = ?",
            (appeal_id,),
        ) as cursor:
            row = await cursor.fetchone()
    if not row:
        return None
    return {
        "id": row[0], "guild_id": row[1], "user_id": row[2], "reason": row[3],
        "status": row[4], "moderator_id": row[5], "decision_reason": row[6],
        "message_id": row[7], "created_at": row[8], "decided_at": row[9],
    }


async def update_appeal(
    appeal_id: int,
    status: str,
    moderator_id: int | None = None,
    decision_reason: str | None = None,
):
    now = datetime.datetime.utcnow().isoformat()
    decided_at = now if status in ("approved", "denied") else None
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            "UPDATE appeals SET status = ?, moderator_id = ?, decision_reason = ?, decided_at = ? WHERE id = ?",
            (status, str(moderator_id) if moderator_id else None, decision_reason, decided_at, appeal_id),
        )
        await db.commit()


async def get_pending_appeals() -> list[dict]:
    """Load all open appeals for view re-registration on startup."""
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute(
            "SELECT id FROM appeals WHERE status IN ('pending', 'info_requested')"
        ) as cursor:
            rows = await cursor.fetchall()
    return [{"id": r[0]} for r in rows]
