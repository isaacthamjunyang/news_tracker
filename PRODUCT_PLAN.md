# AI/Tech News Tracker: Product Plan

**Owner:** Isaac
**Project folder:** `C:\Users\Issac Tham\news_tracker`
**Goal:** A Telegram bot that keeps me up to date on AI and tech news, explains every story in plain English, and helps me prepare lessons for my AI lodge.

> Items marked **(default)** are choices made for you. Change them any time.

---

## What the bot does

### Tech choices
- **Language:** Python 3.12+
- **Telegram:** `python-telegram-bot[job-queue]` v21+ (async, has a built-in scheduler)
- **AI:** Anthropic Claude API. **(default)** `claude-haiku-5-5` for routine summaries (cheap, fast), `claude-sonnet-5-5` for "Tell me more", lessons and custom questions (deeper).
- **Web search:** Tavily
- **Storage:** SQLite (one file, `news.db`)
- **Feeds:** `feedparser` for RSS, `httpx` for APIs
- **Voice:** `gTTS` (free text-to-speech) **(default)**
- **Config:** `python-dotenv`
- **Timezone:** Asia/Singapore **(default)**

### Sources
**News outlets (RSS, free) (default list):** The Verge AI, TechCrunch AI, Ars Technica, MIT Technology Review, VentureBeat AI, Wired, The Register, CNA Tech, The Straits Times (Singapore and World, free stories only), Google AI Blog, OpenAI News, Anthropic News, Hugging Face Blog. Easy to add more in `sources.yaml`.
**Social (Stage 5):** Hacker News (Algolia API), Reddit (subreddit RSS: r/MachineLearning, r/artificial, r/singularity, r/LocalLLaMA), Bluesky (public search API), YouTube (channel uploads via API). X is optional and paid. Instagram is not feasible.

### Every 20 minutes (default)
1. Fetch all sources.
2. Remove duplicates (same link, or headlines that are very similar).
3. Keep only AI/tech stories and score each one for importance from 1 to 10.
4. Score 8+ sends an instant ping (unless it's quiet hours). Everything else waits for the morning digest.

### Story card
- Headline + source + time
- **Plain-English summary** (3 sentences max, no jargon)
- **Why it matters** (2 bullets)
- **Key terms** explained in one line each
- **Hype meter** 🔥 1 to 5, with one line on why
- **Myth vs fact** (only on hyped stories)
- Tag: ✅ Confirmed (with sources) or ⚠️ Unverified (social only)
- 🇸🇬 **Singapore angle** when relevant (IMDA, AI Singapore, local companies, regulation)

### Buttons on each card
Tell me more · Why does this matter · History of this · Save to memory · one button per key concept (e.g. "What is RAG?") · Explain it to a class.
You can also just **type any question** and it answers about the latest story you opened.

### Concepts
- Each concept gets an analogy plus a real example.
- Level buttons: **Simple / More detail / Technical**
- **Concept map:** related ideas shown as buttons (e.g. RAG → embeddings → vector database)
- `/glossary` lists every term seen so far; `/glossary rag` looks one up.
- `/quiz` gives 5 quick questions from recent stories and saved terms.

### Memory and lessons
- **Save to memory** stores the story, summary, tags and your notes.
- `/memorypack week|month [topic]` gives a summary of what you saved, filterable by topic.
- `/lesson [topic]` produces a lesson outline: hook, key idea, analogy, real example, class activity, 3 quiz questions.
- **Timeline:** `/timeline [topic]` shows how a story developed over time.
- **Ask about the past:** `/ask [question]` searches your saved memory first, then the web.

### Notifications
- Instant pings for big stories (score 8+)
- Morning digest at 07:30 **(default)**
- Quiet hours 23:00 to 07:00 **(default)**; big stories are held until morning
- `/follow [topic or company]` and `/unfollow`; followed topics always ping
- Weekly "what changed" recap on Sunday 19:00 **(default)**
- Voice-note version of the digest (`/voice on`)
- Reading streak: daily counter, gentle nudge at 21:00 if you haven't opened anything

### Commands
`/start` `/help` `/digest` `/latest` `/follow` `/unfollow` `/following` `/glossary` `/quiz` `/lesson` `/memorypack` `/timeline` `/ask` `/streak` `/voice` `/quiet` `/sources`

### Database tables
`stories`, `story_sources` (for confirmation), `saved`, `concepts`, `concept_links`, `follows`, `quiz_results`, `streak`, `settings`.

### Folder layout
```
news_tracker/
  main.py              # starts the bot and the scheduler
  config.py            # loads .env
  sources.yaml         # list of feeds
  bot/handlers.py      # commands, buttons, free text
  bot/cards.py         # formats story cards
  news/fetchers.py     # RSS + APIs
  news/social.py       # Stage 5
  news/dedupe.py
  ai/claude.py         # all prompts to Claude
  ai/search.py         # Tavily
  db/models.py         # SQLite tables
  features/            # concepts, quiz, lessons, memory, recap, voice, streak
  requirements.txt
  .env  .gitignore  PRODUCT_PLAN.md
```

### Rules for the code
- Only respond to `TELEGRAM_CHAT_ID`. Ignore everyone else.
- Never print or log API keys.
- If one source fails, log it and carry on.
- Cache Claude answers per story and button, so pressing a button twice doesn't cost twice.
- Keep Telegram messages under 4,096 characters; split if longer.
- Everything is written for a smart non-expert: short sentences, no unexplained jargon.

---

## Build stages
Build one stage at a time and only move on when the current stage works.
1. **Core:** fetch news, remove duplicates, summarise with Claude, send story cards, morning digest, quiet hours.
2. **Buttons and memory:** Tell me more, Why does this matter, History of this, Save to memory, free-text questions, /ask.
3. **Concepts:** concept buttons with Simple / More detail / Technical levels, concept map, /glossary, /quiz.
4. **Lesson tools:** Explain it to a class, /lesson, /memorypack, /timeline, /follow, weekly recap, voice digest, reading streak.
5. **Social sources:** Hacker News, Reddit, Bluesky, YouTube, with Unverified / Confirmed tags.
6. **Deploy:** make it ready for Railway.

---

## Open questions (defaults used until you say otherwise)
1. Hosting: Railway (~US$5/month) or Render (~US$7/month)? **Default: Railway.**
2. Claude budget: cap at about US$15 a month? **Default: yes, set in the Anthropic console.**
3. Timezone Asia/Singapore, digest 07:30, quiet hours 23:00 to 07:00, recap Sunday 19:00? **Default: yes.**
4. Any outlets or YouTube channels you especially trust or want added?
