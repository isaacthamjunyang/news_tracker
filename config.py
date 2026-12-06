import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

_ROOT = Path(__file__).resolve().parent
load_dotenv(_ROOT / ".env")

# USD per 1M tokens (update when Anthropic prices change)
CLAUDE_PRICE_PER_MILLION: dict[str, tuple[float, float]] = {
    "claude-haiku-5-5": (0.10, 0.50),
    "claude-sonnet-5-5": (2.0, 10.0),
}

TAVILY_COST_PER_SEARCH_USD = 0.008


def _req(name: str) -> str:
    val = os.getenv(name, "").strip()
    if not val:
        raise ValueError(f"Missing required env var: {name}")
    return val


def _opt(name: str, default: str = "") -> str:
    return os.getenv(name, default).strip()


@dataclass(frozen=True)
class Config:
    telegram_bot_token: str
    telegram_chat_id: int
    anthropic_api_key: str
    tavily_api_key: str
    youtube_api_key: str
    gnews_api_key: str
    timezone: str
    fetch_every_minutes: int
    quiet_hours: str
    digest_time: str
    evening_digest_time: str
    weekly_report_time: str
    db_path: str
    sources_path: str
    monthly_budget_usd: float
    daily_budget_usd: float
    tavily_monthly_credits: int
    bitly_token: str

    @property
    def weekly_report_days(self) -> tuple[int, ...]:
        return parse_weekly_report_time(self.weekly_report_time)[0]

    @property
    def weekly_report_hm(self) -> tuple[int, int]:
        sched = parse_weekly_report_time(self.weekly_report_time)
        return sched[1], sched[2]

    @property
    def quiet_start(self) -> tuple[int, int]:
        return _parse_hm(self.quiet_hours.split("-")[0].strip())

    @property
    def quiet_end(self) -> tuple[int, int]:
        return _parse_hm(self.quiet_hours.split("-")[1].strip())


def _parse_hm(s: str) -> tuple[int, int]:
    h, m = s.split(":")
    return int(h), int(m)


# python-telegram-bot 20+ numbers days 0-6 as Sunday-Saturday.
_DOW_MAP = {
    "SUN": 0,
    "MON": 1,
    "TUE": 2,
    "WED": 3,
    "THU": 4,
    "FRI": 5,
    "SAT": 6,
}


def parse_weekly_report_time(raw: str) -> tuple[tuple[int, ...], int, int]:
    """Parse e.g. SUN 20:00 into (days tuple, hour, minute)."""
    text = (raw or "SUN 20:00").strip().upper()
    parts = text.split()
    if len(parts) != 2:
        return (0,), 20, 0
    dow = _DOW_MAP.get(parts[0][:3], 0)
    try:
        h, m = _parse_hm(parts[1])
    except (ValueError, TypeError):
        h, m = 20, 0
    return (dow,), h, m


def estimate_claude_cost_usd(model: str, input_tokens: int, output_tokens: int) -> float:
    prices = CLAUDE_PRICE_PER_MILLION.get(model, (2.0, 10.0))
    return (input_tokens * prices[0] + output_tokens * prices[1]) / 1_000_000


def load_config() -> Config:
    return Config(
        telegram_bot_token=_req("TELEGRAM_BOT_TOKEN"),
        telegram_chat_id=int(_req("TELEGRAM_CHAT_ID")),
        anthropic_api_key=_req("ANTHROPIC_API_KEY"),
        tavily_api_key=_opt("TAVILY_API_KEY"),
        youtube_api_key=_opt("YOUTUBE_API_KEY"),
        gnews_api_key=_opt("GNEWS_API_KEY"),
        timezone=_opt("TIMEZONE", "Asia/Singapore"),
        fetch_every_minutes=int(_opt("FETCH_EVERY_MINUTES", "120")),
        quiet_hours=_opt("QUIET_HOURS", "00:00-07:00"),
        digest_time=_opt("DIGEST_TIME", "07:30"),
        evening_digest_time=_opt("EVENING_DIGEST_TIME", "18:00"),
        weekly_report_time=_opt("WEEKLY_REPORT_TIME", "SUN 20:00"),
        db_path=_opt("DB_PATH", "news.db"),
        sources_path=str(_ROOT / "sources.yaml"),
        monthly_budget_usd=float(_opt("MONTHLY_BUDGET_USD", "9")),
        daily_budget_usd=float(_opt("DAILY_BUDGET_USD", "0.50")),
        tavily_monthly_credits=int(_opt("TAVILY_MONTHLY_CREDITS", "1000")),
        bitly_token=_opt("BITLY_TOKEN"),
    )