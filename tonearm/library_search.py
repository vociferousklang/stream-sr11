"""Forgiving, ranked text matching for the owner's library search.

Pure text logic: no database, socket or device access.  The exact catalogue
text is never changed; folding is applied to temporary copies only.

Policy:

- Case, accents and apostrophes are ignored ("fjord" finds "Fjörd"), and
  letters that Unicode does not decompose are spelled out ("ø" as "o").
- "&" and "and" are the same word; other punctuation separates words.  Words
  joined by punctuation also match when typed together ("acdc" finds "AC/DC").
- Every word of the query must match, in any order, and the words may be
  spread over a title and its artist or album ("miles blue" finds "Kind of
  Blue" by Giles Marsh).
- One- and two-letter Latin words match only at the start of a word.
- A query of punctuation only is a literal substring test.
"""
from dataclasses import dataclass
import re
from typing import Iterable, Optional, Sequence, Tuple
import unicodedata


# Letters without a Unicode decomposition. Applied after case folding.
_LETTERS = str.maketrans({
    "ø": "o", "æ": "ae", "œ": "oe", "đ": "d", "ð": "d", "þ": "th",
    "ł": "l", "ı": "i", "ħ": "h",
})
_APOSTROPHES = re.compile("['’‘ʼ`´′]")
_WORDS = re.compile(r"[^\W_]+")

# Match quality, best first.
EXACT = 0
STARTS_WITH = 1
PHRASE = 2
WORD_STARTS = 3
ANYWHERE = 4
# The match needed the artist or album as well as the entry's own name.
RELATED = 5


def _fold_letters(value: str) -> str:
    # Apostrophes go first: NFKD turns a spacing acute into space + accent.
    value = _APOSTROPHES.sub("", value)
    decomposed = unicodedata.normalize("NFKD", value).casefold()
    # Case folding can produce new combining marks, so strip them last.
    stripped = "".join(
        char for char in unicodedata.normalize("NFKD", decomposed)
        if not unicodedata.combining(char)
    )
    return unicodedata.normalize("NFC", stripped).translate(_LETTERS)


def _chunks(value: str) -> Tuple[Tuple[str, ...], ...]:
    """Words of each space-separated piece: "AC/DC Live" -> (ac, dc), (live)."""
    result = []
    for piece in _fold_letters(value).split():
        words = tuple(_WORDS.findall(piece.replace("&", " and ")))
        if words:
            result.append(words)
    return tuple(result)


@dataclass(frozen=True)
class FoldedText:
    """One catalogue value prepared for matching."""

    literal: str
    phrase: str
    compact: str
    joined: Tuple[str, ...]

    @classmethod
    def of(cls, value: Optional[str]) -> "FoldedText":
        text = value or ""
        chunks = _chunks(text)
        words = [word for chunk in chunks for word in chunk]
        return cls(
            literal=unicodedata.normalize("NFKC", text).casefold(),
            phrase=" " + " ".join(words) if words else "",
            compact="".join(words),
            joined=tuple("".join(chunk) for chunk in chunks if len(chunk) > 1),
        )

    @property
    def without_article(self) -> str:
        return self.phrase[4:] if self.phrase.startswith(" the ") else self.phrase


@dataclass(frozen=True)
class _Token:
    """One space-separated piece of the query."""

    phrase: str
    joined: str
    prefix_only: bool

    def quality(self, text: FoldedText) -> Optional[int]:
        """WORD_STARTS, ANYWHERE, or None when the piece is absent."""
        if " " + self.phrase in text.phrase:
            return WORD_STARTS
        if any(value.startswith(self.joined) for value in text.joined):
            return WORD_STARTS
        # "AC/DC" typed against a name tagged "ACDC".
        if self.phrase != self.joined and " " + self.joined in text.phrase:
            return WORD_STARTS
        if not self.prefix_only and self.phrase in text.phrase:
            return ANYWHERE
        return None


class SearchQuery:
    """A parsed query. ``rank`` returns a sortable quality, or None."""

    def __init__(self, text: str):
        self._literal = " ".join(
            unicodedata.normalize("NFKC", text).casefold().split()
        )
        chunks = _chunks(text)
        self._tokens = tuple(
            _Token(
                phrase=" ".join(words),
                joined="".join(words),
                prefix_only=len("".join(words)) <= 2
                and "".join(words).isascii(),
            )
            for words in chunks
        )
        self._phrase = " ".join(token.phrase for token in self._tokens)
        self._compact = "".join(token.joined for token in self._tokens)

    def _own_rank(self, text: FoldedText) -> Optional[int]:
        """Quality of a match within one value only."""
        if not self._tokens:
            return ANYWHERE if self._literal in text.literal else None
        qualities = [token.quality(text) for token in self._tokens]
        if any(quality is None for quality in qualities):
            return None
        bare = text.without_article
        if self._compact in (text.compact, bare.replace(" ", "")):
            return EXACT
        start = " " + self._phrase
        if text.phrase.startswith(start) or bare.startswith(start):
            return STARTS_WITH
        if start in text.phrase:
            return PHRASE
        return max(qualities)

    def rank(self, name: FoldedText,
             related: Iterable[FoldedText] = ()) -> Optional[int]:
        """Best match quality for an entry, or None when it does not match.

        ``related`` values (artist, album) may supply any of the words.  Such
        matches rank after every match in the entry's own name.
        """
        own = self._own_rank(name)
        if own is not None:
            return own
        related = tuple(related)
        ranks = [
            rank for rank in (self._own_rank(value) for value in related)
            if rank is not None
        ]
        if ranks:
            return RELATED + min(ranks)
        if not self._tokens:
            return None
        values: Sequence[FoldedText] = (name,) + related
        worst = WORD_STARTS
        for token in self._tokens:
            found = [
                quality for quality in (token.quality(v) for v in values)
                if quality is not None
            ]
            if not found:
                return None
            worst = max(worst, min(found))
        return RELATED + worst
