"""Offline tests for the forgiving, ranked library search."""
from pathlib import Path
import tempfile
import unittest

from streamsr11.cached_library import CachedLibrary
from streamsr11.library_engine import MusicLibrary
from streamsr11.library_search import (
    ANYWHERE,
    EXACT,
    PHRASE,
    RELATED,
    STARTS_WITH,
    WORD_STARTS,
    FoldedText,
    SearchQuery,
)

from tests.test_cached_library import _snapshot


def rank(query, name, *related):
    return SearchQuery(query).rank(
        FoldedText.of(name), [FoldedText.of(value) for value in related],
    )


class MatchingTests(unittest.TestCase):
    def test_accents_case_and_special_letters_are_ignored(self):
        for query, name in (
            ("fjord", "Fjörd"), ("FJÖRD", "Fjörd"), ("fjörd", "Fjord"),
            ("Fjörd", "Fjörd"), ("royksopp", "Röyksopp"),
            ("mo", "MØ"), ("aegir", "Ægir"), ("strasse", "Straße"),
            ("motley crue", "Mötley Crüe"),
        ):
            self.assertEqual(rank(query, name), EXACT, (query, name))

    def test_punctuation_is_optional(self):
        for query, name in (
            ("acdc", "AC/DC"), ("ac dc", "AC/DC"), ("ac/dc", "AC/DC"),
            ("ac/dc", "ACDC"), ("rem", "R.E.M."), ("r.e.m.", "REM"),
            ("jay z", "Jay-Z"), ("dont stop", "Don’t Stop"),
            ("don't stop", "Don’t Stop"), ("round twilight", "’Round Twilight"),
            ("simon and garfunkel", "Simon & Garfunkel"),
            ("simon & garfunkel", "Simon and Garfunkel"),
            ("beatles", "The Beatles"),
        ):
            self.assertEqual(rank(query, name), EXACT, (query, name))
        self.assertIsNotNone(rank("acd", "AC/DC"))
        self.assertIsNotNone(rank("acdc live", "AC/DC Live at Donington"))

    def test_words_do_not_join_across_spaces(self):
        self.assertIsNone(rank("there", "The Red One"))
        self.assertIsNone(rank("r.e.m.", "Right Every Moment"))

    def test_every_word_must_match_in_any_order(self):
        self.assertEqual(rank("blue kind", "Kind of Blue"), WORD_STARTS)
        self.assertIsNone(rank("kind green", "Kind of Blue"))

    def test_words_may_be_spread_over_related_values(self):
        self.assertGreaterEqual(
            rank("giles blue", "Kind of Blue", "Giles Marsh"), RELATED,
        )
        self.assertIsNone(rank("giles green", "Kind of Blue", "Giles Marsh"))

    def test_short_latin_words_match_only_word_starts(self):
        self.assertIsNone(rank("ar", "Heart"))
        self.assertEqual(rank("ear", "Heart"), ANYWHERE)

    def test_non_latin_text_and_symbol_queries(self):
        self.assertIsNotNone(rank("艺术", "未知艺术家"))
        self.assertEqual(rank("!!!", "!!! (Chk Chk Chk)"), ANYWHERE)
        self.assertIsNone(rank("!!!", "Help!"))
        self.assertIsNone(rank("%", "Plain"))

    def test_quality_order(self):
        ranks = [
            rank("blue", name) for name in (
                "Blue", "Blue Wagon", "Kind of Blue", "Trueblue",
            )
        ]
        self.assertEqual(ranks, [EXACT, STARTS_WITH, PHRASE, ANYWHERE])
        self.assertLess(ranks[-1], rank("blue", "Parachutes", "Blue"))


class CachedSearchTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        path = Path(directory.name) / "catalogue.sqlite"
        library = MusicLibrary(path)
        try:
            library.import_catalogue(_snapshot([
                ("Kind of Blue", [
                    ("So What", "Giles Marsh", {}),
                    ("Blue in Green", "Giles Marsh", {}),
                ]),
                ("Back in Black", [
                    ("Hells Bells", "AC/DC", {}),
                    ("Back in Black", "AC/DC", {}),
                ]),
                ("Evergreen", [("Jóga", "Fjörd", {})]),
                ("Jazz Moods", [
                    ("Solar", "Giles Marsh", {}),
                    ("Blue Wagon", "John Thornley", {}),
                ]),
                ("Blue", [("Carey", "Joni Mitchell", {})]),
                ("Filler", [
                    (f"Filler {number:02d}", "Filler Band", {})
                    for number in range(30)
                ]),
            ]))
        finally:
            library.close()
        self.cached = CachedLibrary(path, profile_key="mac-profile")
        self.addCleanup(self.cached.close)

    def names(self, query, kind, **options):
        key = "title" if kind == "tracks" else "name"
        return [item[key] for item in self.cached.search(query, **options)[kind]]

    def test_artist_search_includes_albums_with_compilations_last(self):
        self.assertEqual(
            self.names("giles marsh", "albums"), ["Kind of Blue", "Jazz Moods"],
        )
        self.assertEqual(self.names("fjord", "albums"), ["Evergreen"])
        self.assertEqual(self.names("acdc", "albums"), ["Back in Black"])

    def test_words_are_not_gathered_from_two_artists(self):
        self.assertEqual(self.names("giles thornley", "albums"), [])

    def test_various_artists_label_is_not_searched(self):
        self.assertEqual(self.names("various", "albums"), [])

    def test_best_matches_come_first(self):
        self.assertEqual(
            self.names("blue", "albums"), ["Blue", "Kind of Blue"],
        )
        self.assertEqual(
            self.names("blue", "tracks"),
            ["Blue in Green", "Blue Wagon", "Carey", "So What"],
        )
        self.assertEqual(self.names("giles blue", "albums"), ["Kind of Blue"])

    def test_totals_scope_and_paging(self):
        result = self.cached.search("filler")
        self.assertEqual(len(result["tracks"]), 20)
        self.assertEqual(result["totals"], {
            "albums": 1, "artists": 1, "genres": 0, "tracks": 30,
        })
        rest = self.cached.search("filler", scope="tracks", offset=20)
        self.assertEqual(rest["albums"], [])
        self.assertEqual(
            [item["title"] for item in result["tracks"] + rest["tracks"]],
            [f"Filler {number:02d}" for number in range(30)],
        )
        with self.assertRaises(ValueError):
            self.cached.search("filler", scope="bogus")

    def test_tracks_carry_ids_for_their_artist_and_album(self):
        track = self.cached.search("joga")["tracks"][0]
        self.assertEqual(
            self.cached.artist(track["artist_id"])["artist"]["name"], "Fjörd",
        )
        self.assertEqual(
            self.cached.album(track["album_id"])["album"]["name"], "Evergreen",
        )

    def test_invalid_text_is_rejected(self):
        for text in ("", "  ", "\x00", "x" * 257):
            with self.assertRaises(ValueError):
                self.cached.search(text)


if __name__ == "__main__":
    unittest.main()
