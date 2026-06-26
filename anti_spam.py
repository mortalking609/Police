"""
Advanced anti-spam engine.
All tuneable constants live in SpamConfig — no need to touch main.py.
"""
import re
import time
from collections import defaultdict

# ── Configuration ──────────────────────────────────────────────────────────────

class SpamConfig:
    RATE_THRESHOLD   = 5        # max messages allowed inside RATE_WINDOW
    RATE_WINDOW      = 5.0      # seconds for rate-limit window
    COOLDOWN         = 0.5      # minimum seconds between any two messages
    DUPLICATE_MAX    = 3        # identical messages allowed inside DUPE_WINDOW
    DUPE_WINDOW      = 10.0     # seconds for duplicate window
    LINK_FILTER      = True     # delete messages containing non-whitelisted links
    LINK_WHITELIST   = {        # domains that are always allowed
        "discord.com",
        "discord.gg",
        "tenor.com",
        "giphy.com",
    }
    MUTE_DURATION    = 60       # seconds a caught spammer stays muted


# ── Internal helpers ───────────────────────────────────────────────────────────

_URL_RE = re.compile(r"https?://[^\s]+|www\.[^\s]+", re.IGNORECASE)


def _domain(url: str) -> str:
    """Extract the bare domain from a URL string."""
    url = re.sub(r"^https?://", "", url, flags=re.IGNORECASE)
    url = re.sub(r"^www\.", "", url, flags=re.IGNORECASE)
    return url.split("/")[0].lower()


# ── SpamResult ─────────────────────────────────────────────────────────────────

class SpamResult:
    __slots__ = ("is_spam", "reason")

    def __init__(self, is_spam: bool, reason: str = ""):
        self.is_spam = is_spam
        self.reason  = reason

    def __bool__(self):
        return self.is_spam


# ── SpamChecker ────────────────────────────────────────────────────────────────

class SpamChecker:
    """
    Stateful per-bot-instance spam checker.
    Call .check(user_id, content) for every non-bot message.
    """

    def __init__(self):
        # rate limiting
        self._rate:  dict[int, list[float]]         = defaultdict(list)
        # cooldown
        self._last:  dict[int, float]               = {}
        # duplicate detection: user_id → {normalised_content: [timestamps]}
        self._dupes: dict[int, dict[str, list[float]]] = defaultdict(lambda: defaultdict(list))

    # ── public ────────────────────────────────────────────────────────────────

    def check(self, user_id: int, content: str) -> SpamResult:
        now = time.monotonic()

        result = (
            self._check_cooldown(user_id, now)
            or self._check_rate(user_id, now)
            or self._check_duplicates(user_id, content, now)
            or self._check_links(content)
        )
        return result or SpamResult(False)

    # ── private checks ────────────────────────────────────────────────────────

    def _check_cooldown(self, user_id: int, now: float) -> SpamResult | None:
        last = self._last.get(user_id, 0.0)
        self._last[user_id] = now
        if now - last < SpamConfig.COOLDOWN:
            return SpamResult(True, "sending messages too fast (cooldown)")
        return None

    def _check_rate(self, user_id: int, now: float) -> SpamResult | None:
        bucket = self._rate[user_id]
        bucket.append(now)
        cutoff = now - SpamConfig.RATE_WINDOW
        self._rate[user_id] = [t for t in bucket if t > cutoff]
        if len(self._rate[user_id]) > SpamConfig.RATE_THRESHOLD:
            return SpamResult(
                True,
                f"too many messages ({SpamConfig.RATE_THRESHOLD}+ in {SpamConfig.RATE_WINDOW}s)",
            )
        return None

    def _check_duplicates(self, user_id: int, content: str, now: float) -> SpamResult | None:
        key    = content.strip().lower()
        bucket = self._dupes[user_id][key]
        bucket.append(now)
        cutoff = now - SpamConfig.DUPE_WINDOW
        self._dupes[user_id][key] = [t for t in bucket if t > cutoff]
        if len(self._dupes[user_id][key]) >= SpamConfig.DUPLICATE_MAX:
            return SpamResult(
                True,
                f"duplicate message sent {SpamConfig.DUPLICATE_MAX}+ times",
            )
        return None

    def _check_links(self, content: str) -> SpamResult | None:
        if not SpamConfig.LINK_FILTER:
            return None
        urls = _URL_RE.findall(content)
        if not urls:
            return None
        for url in urls:
            dom = _domain(url)
            if not any(allowed in dom for allowed in SpamConfig.LINK_WHITELIST):
                return SpamResult(True, f"links are not allowed (`{dom}`)")
        return None
