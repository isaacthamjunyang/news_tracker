# Railway deployment

## Service type

Deploy as a **Worker** (not a web service). The bot uses long polling via `python main.py`.

The `Procfile` defines:

```text
worker: python main.py
```

## Persistent database

Mount a **volume** (for example at `/data`) and set:

```bash
DB_PATH=/data/news.db
```

The app creates the parent directory if it does not exist.

## Required environment variables

| Variable | Description |
|----------|-------------|
| `TELEGRAM_BOT_TOKEN` | Bot token from [@BotFather](https://t.me/BotFather) |
| `TELEGRAM_CHAT_ID` | Your Telegram user/chat id (private bot) |
| `ANTHROPIC_API_KEY` | Claude API key |

## Optional environment variables

| Variable | Default | Description |
|----------|---------|-------------|
| `DB_PATH` | `news.db` | SQLite file path (use volume on Railway) |
| `TAVILY_API_KEY` | empty | Web search for thin articles |
| `TIMEZONE` | `Asia/Singapore` | Digest and quiet hours |
| `FETCH_EVERY_MINUTES` | `120` | RSS fetch interval |
| `QUIET_HOURS` | `00:00-07:00` | No fetching or instant alerts; catch-up fetch when they end |
| `DIGEST_TIME` | `07:30` | Morning digest (local time) |
| `EVENING_DIGEST_TIME` | `18:00` | Evening digest (local time) |
| `WEEKLY_REPORT_TIME` | `SUN 20:00` | Auto `/week` report (day + time, local) |
| `TAVILY_MONTHLY_CREDITS` | `1000` | Tavily search credits per month (question answers only) |
| `MONTHLY_BUDGET_USD` | `9` | Budget alerts; above it, story analysis uses the lighter model |
| `DAILY_BUDGET_USD` | `0.50` | Above it, story analysis uses the lighter model until midnight |
| `YOUTUBE_API_KEY` | empty | Reserved |
| `GNEWS_API_KEY` | empty | Reserved |

## Python version

`runtime.txt` and `.python-version` pin **Python 3.14** (the version the bot is tested on locally).

## Logs

Logging goes to **stdout** only (Railway log stream). No log files are written.

## Build

Set the start command to use the Procfile worker, or run:

```bash
pip install -r requirements.txt
python main.py
```

Ensure `sources.yaml` is included in the repo (bundled with the code).