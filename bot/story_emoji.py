from __future__ import annotations

import re

from db.models import Story

DEFAULT_EMOJI = "📰"

# Order: more specific topics first; first match wins.
_TOPIC_RULES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("🇸🇬", ("singapore", "mas ", " imda", "grab ", " sea ltd")),
    ("💸", ("funding", "investment", "raised", "valuation", "deal", "acquisition", "ipo")),
    ("📈", ("earnings", "revenue", "stock", "shares", "market cap", "rally", "profit")),
    ("📉", ("layoff", "job cut", "downturn", "loss", "decline", "bankrupt")),
    ("🔌", ("chip", "semiconductor", "nvidia", "tsmc", "asic", "gpu", "foundry")),
    ("🖥️", ("data centre", "data center", "cloud", "aws", "azure", "hyperscaler")),
    ("⚡", ("power grid", "energy use", "electricity", "nuclear", "megawatt")),
    ("🤖", ("chatbot", "large language", " llm", "gpt", "claude", "gemini", "ai model")),
    ("🧠", ("breakthrough", "research paper", "benchmark", "arxiv", "neurips")),
    ("🔓", ("open source", "open-weight", "open weight", "apache", "mit license")),
    ("🏛️", ("regulation", "congress", "parliament", "senate", "eu ", "white house", "policy")),
    ("⚖️", ("lawsuit", "court", "copyright", "antitrust", "sued", "settlement")),
    ("🌏", ("china", "u.s.-china", "geopolitic", "export control", "sanction")),
    ("🛡️", ("cybersecurity", "hack", "breach", "ransomware", "malware")),
    ("🕵️", ("espionage", "smuggling", "spy", "intelligence")),
    ("🔐", ("privacy", "encryption", "surveillance", "gdpr")),
    ("📱", ("iphone", "android", "smartphone", "pixel", "samsung galaxy")),
    ("🥽", ("ar/", "vr", "vision pro", "quest", "wearable", "headset")),
    ("🎮", ("gaming", "xbox", "playstation", "steam", "esports")),
    ("🚗", ("tesla", "self-driving", "autonomous vehicle", "ev ", "electric vehicle")),
    ("✈️", ("aviation", "airline", "boeing", "airbus")),
    ("🚀", ("spacex", "rocket", "orbit", "nasa", "satellite launch")),
    ("🦾", ("robot", "humanoid", "robotics", "warehouse automation")),
    ("🏥", ("health", "hospital", "fda", "clinical", "medicine", "drug")),
    ("🧬", ("biotech", "genome", "crispr", "pharma")),
    ("🎓", ("education", "university", "student", "school")),
    ("💼", ("workplace", "hiring", "remote work", "union", "labour", "labor")),
    ("🎨", ("music", "film", "creative", "artist", "hollywood")),
    ("📺", ("streaming", "netflix", "disney+", "entertainment", "tv ")),
    ("📰", ("journalism", "newsroom", "publisher", "newspaper")),
    ("🏦", ("bank", "fintech", "visa", "mastercard", "payment")),
    ("🪙", ("crypto", "bitcoin", "ethereum", "blockchain")),
    ("🛒", ("e-commerce", "retail", "amazon", "shopee", "lazada")),
    ("🏭", ("manufacturing", "industrial", "factory", "supply chain")),
    ("🌱", ("climate", "carbon", "sustainab", "renewable", "emissions")),
    ("👤", ("ceo", "founder", "executive", "appointed", "step down", "resign")),
    ("🤝", ("partnership", "collaborat", "merger", "alliance")),
    ("⚠️", ("safety", "misuse", "risk", "ban", "halt", "recall")),
)


def headline_emoji_for_content(
    headline: str,
    summary: str = "",
    why_it_matters: str = "",
) -> str:
    hay = " ".join(
        [
            (headline or "").lower(),
            (summary or "").lower(),
            (why_it_matters or "")[:400].lower(),
        ]
    )
    hay = f" {hay} "
    for emoji, keywords in _TOPIC_RULES:
        for kw in keywords:
            if kw.startswith(" ") or kw.endswith(" "):
                if kw in hay:
                    return emoji
            elif re.search(rf"\b{re.escape(kw.strip())}\b", hay):
                return emoji
    return DEFAULT_EMOJI


def topic_emoji_for_story(story: Story) -> str:
    stored = (getattr(story, "headline_emoji", None) or "").strip()
    if stored:
        return stored
    return headline_emoji_for_content(
        story.headline,
        story.summary or "",
        story.why_it_matters or "",
    )