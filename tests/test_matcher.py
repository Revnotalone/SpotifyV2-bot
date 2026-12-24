from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core.db import Database  # noqa: E402
from services.matcher import (  # noqa: E402
    accuracy,
    candidate_score,
    duration_ok,
    duration_plausible,
    normalize_text,
)
from services.models import Track  # noqa: E402


class MatcherTests(unittest.TestCase):
    def test_normalize(self):
        self.assertEqual(normalize_text("  Hujan Bulan Juni — Tulus! "), "hujan bulan juni tulus")
        self.assertEqual(normalize_text("Café & Dîner"), "cafe and diner")

    def test_accuracy_exact_title(self):
        self.assertEqual(accuracy("secukupnya", "Secukupnya", "Hindia"), 100)
        self.assertEqual(
            accuracy("hindia secukupnya", "Secukupnya", "Hindia"), 100
        )

    def test_accuracy_exact_full(self):
        self.assertEqual(
            accuracy("never gonna give you up", "Never Gonna Give You Up", "Rick Astley"),
            100,
        )

    def test_accuracy_relative_order(self):
        good = accuracy("hindia secukupnya", "Secukupnya", "Hindia")
        remix = accuracy(
            "hindia secukupnya", "Secukupnya - Dipha Barus Remix", "Hindia, Dipha Barus"
        )
        unrelated = accuracy("hindia secukupnya", "Evaluasi", "Hindia")
        self.assertGreater(good, remix)
        self.assertGreater(remix, unrelated)
        self.assertLess(unrelated, 50)

    def test_candidate_score(self):
        target_title = "Secukupnya"
        target_artist = "Hindia"
        target_dur = 205.466
        official = candidate_score(
            target_title, target_artist, target_dur,
            "Hindia - Secukupnya (Official Audio)", 205.5,
        )
        karaoke = candidate_score(
            target_title, target_artist, target_dur,
            "Secukupnya Karaoke Version", 205.5,
        )
        wrong_dur = candidate_score(
            target_title, target_artist, target_dur,
            "Hindia - Secukupnya (Live Concert 1 Hour)", 3600.0,
        )
        self.assertGreater(official, karaoke)
        self.assertGreater(official, wrong_dur)

    def test_candidate_score_prefers_official_channel(self):
        official = candidate_score(
            "empty.", "Nereus Alvin, Revolt Belabuana", 250.0,
            "empty.", 251.0, "Nereus Alvin - Topic",
        )
        lyrics = candidate_score(
            "empty.", "Nereus Alvin, Revolt Belabuana", 250.0,
            "Nereus Alvin - empty. (feat Revolt Belabuana) Lyrics", 251.0,
            "Penamacet",
        )
        self.assertGreater(official, lyrics)

    def test_duration_ok_strict(self):
        # Teaser SoundCloud 30 dtk untuk track 4:10 wajib ditolak.
        self.assertFalse(duration_ok(250.0, 30.0))
        self.assertFalse(duration_ok(250.0, 31.0))
        # Upload penuh dengan selisih wajar diterima.
        self.assertTrue(duration_ok(250.0, 250.03))
        self.assertTrue(duration_ok(250.0, 242.6))
        self.assertTrue(duration_ok(250.0, 256.2))
        # Track pendek (<45s) toleransi 20 dtk.
        self.assertTrue(duration_ok(30.0, 30.0))
        self.assertFalse(duration_ok(150.0, 30.0))

    def test_duration_plausible_rejects_short_clip(self):
        # Track 4:10, kandidat klip SoundCloud 30 detik -> ditolak.
        self.assertFalse(duration_plausible(250.0, 30.0))
        # Durasi mirip (cover/upload penuh) -> diterima.
        self.assertTrue(duration_plausible(250.0, 242.6))
        self.assertTrue(duration_plausible(250.0, 256.2))
        # Kompilasi/mix jauh lebih panjang -> ditolak.
        self.assertFalse(duration_plausible(250.0, 3600.0))
        # Durasi tidak diketahui -> tidak bisa difilter.
        self.assertTrue(duration_plausible(250.0, None))


class DatabaseTests(unittest.TestCase):
    def setUp(self):
        fd, self.path = tempfile.mkstemp(suffix=".db")
        os.close(fd)
        self.db = Database(self.path)
        self.track = Track(
            id="5drW6PGRxkE6MxttzVLNk5",
            title="Secukupnya",
            artists="Hindia",
            album="Menari Dengan Bayangan",
            cover_url="https://example.com/cover.jpg",
            duration_ms=205466,
            url="https://open.spotify.com/track/5drW6PGRxkE6MxttzVLNk5",
        )

    def tearDown(self):
        self.db.close()
        try:
            os.unlink(self.path)
        except OSError:
            pass

    def test_track_and_favorites(self):
        self.db.upsert_track(self.track)
        self.assertEqual(self.db.get_track(self.track.id).title, "Secukupnya")
        self.assertTrue(self.db.toggle_favorite(1, self.track.id))
        self.assertTrue(self.db.is_favorite(1, self.track.id))
        self.assertEqual(self.db.count_favorites(1), 1)
        self.assertEqual(self.db.list_favorites(1)[0].id, self.track.id)
        self.assertFalse(self.db.toggle_favorite(1, self.track.id))
        self.assertEqual(self.db.count_favorites(1), 0)

    def test_history_dedup(self):
        self.db.add_history(1, "hindia secukupnya")
        self.db.add_history(1, "hindia secukupnya")
        self.db.add_history(1, "tulus")
        entries = self.db.list_history(1)
        self.assertEqual({q for q, _ in entries}, {"hindia secukupnya", "tulus"})
        self.assertEqual(len(entries), 2)


if __name__ == "__main__":
    unittest.main()
