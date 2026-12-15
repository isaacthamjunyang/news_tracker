import sqlite3
import tempfile
import unittest
from pathlib import Path

from db.models import Database


class PaywalledCleanupTests(unittest.TestCase):
    def test_switches_to_free_outlet_or_removes(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            path = str(Path(tmp) / "t.db")
            db = Database(path)
            with sqlite3.connect(path) as conn:
                conn.execute("DELETE FROM settings WHERE key = 'paywalled_outlets_cleanup_v1'")
                for sid, url, src in [
                    (1, "https://www.theverge.com/a", "The Verge AI"),
                    (2, "https://www.wired.com/story/b", "Wired AI"),
                    (3, "https://techcrunch.com/c", "TechCrunch AI"),
                ]:
                    conn.execute(
                        "INSERT INTO stories (id, url, headline, source_name, created_at) "
                        "VALUES (?, ?, 'h', ?, '2026-12-15')",
                        (sid, url, src),
                    )
                conn.execute(
                    "INSERT INTO story_sources (story_id, source_name, source_url) "
                    "VALUES (1, 'Ars Technica', 'https://arstechnica.com/x')"
                )
                conn.execute(
                    "INSERT INTO story_sources (story_id, source_name, source_url) "
                    "VALUES (3, 'MIT Technology Review', 'https://www.technologyreview.com/y')"
                )
            Database(path)
            with sqlite3.connect(path) as conn:
                rows = dict(conn.execute("SELECT id, url FROM stories").fetchall())
                srcs = conn.execute("SELECT source_url FROM story_sources").fetchall()
            self.assertEqual(rows, {1: "https://arstechnica.com/x", 3: "https://techcrunch.com/c"})
            self.assertEqual(srcs, [("https://arstechnica.com/x",)])


if __name__ == "__main__":
    unittest.main()
