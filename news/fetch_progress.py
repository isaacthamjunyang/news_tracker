from __future__ import annotations

import time
from dataclasses import dataclass, field


@dataclass
class FetchProgress:
    running: bool = False
    phase: str = "idle"  # idle | scraping | analysing
    cycle_started_at: float | None = None
    sites_total: int = 0
    sites_done: int = 0
    stories_total: int = 0
    stories_done: int = 0
    failing: list[str] = field(default_factory=list)
    last_site_seconds: float = 0.0
    # Timing for this cycle, used to make future time estimates accurate.
    site_seconds: list[float] = field(default_factory=list)
    analysis_started_at: float | None = None
    analysis_done_at: float | None = None

    def begin_scrape(self, sites_total: int) -> None:
        self.running = True
        self.phase = "scraping"
        self.cycle_started_at = time.monotonic()
        self.sites_total = sites_total
        self.sites_done = 0
        self.stories_total = 0
        self.stories_done = 0
        self.failing = []
        self.last_site_seconds = 0.0
        self.site_seconds = []
        self.analysis_started_at = None
        self.analysis_done_at = None

    def begin_analysis(self, stories_total: int) -> None:
        self.phase = "analysing"
        self.stories_total = stories_total
        self.stories_done = 0
        self.analysis_started_at = time.monotonic()
        self.analysis_done_at = self.analysis_started_at if stories_total == 0 else None

    def complete_site(self, name: str, *, ok: bool, seconds: float) -> None:
        self.sites_done += 1
        self.last_site_seconds = seconds
        self.site_seconds.append(seconds)
        if not ok:
            self.failing.append(name)

    def complete_story(self) -> None:
        self.stories_done += 1
        if self.stories_done >= self.stories_total and self.analysis_done_at is None:
            self.analysis_done_at = time.monotonic()

    def timing_summary(self) -> dict[str, float] | None:
        """How long each part of this cycle took (None if it never got going)."""
        if self.cycle_started_at is None or not self.site_seconds:
            return None
        now = time.monotonic()
        analysis_start = self.analysis_started_at or now
        analysis_end = self.analysis_done_at or now
        return {
            "sites": float(len(self.site_seconds)),
            "per_site": sum(self.site_seconds) / len(self.site_seconds),
            "stories": float(self.stories_total),
            "analysis": max(0.0, analysis_end - analysis_start),
            "tail": max(0.0, now - analysis_end),
            "total": now - self.cycle_started_at,
        }

    def finish(self) -> None:
        self.running = False
        self.phase = "idle"
        self.cycle_started_at = None
