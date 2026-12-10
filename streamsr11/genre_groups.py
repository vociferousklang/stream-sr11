"""Group the many spellings of genre tags for browsing.

The catalogue keeps every genre tag exactly as the files have it.  This module
only maps a tag to one or more broad groups for the album filter, so
"Alternative-Rock", "Alt. Rock" and "AlternRock" can be browsed together.  A
combined tag such as "Funk/Soul/Reggae" belongs to every group it names.  A
part that is not recognised keeps its own name as a group; nothing is guessed.
"""
import re
import unicodedata
from typing import Iterable, Optional, Tuple


UNKNOWN = "Unknown"

_GROUPS = {
    "Alternative": (
        "alternative", "alternative rock", "alt rock", "alternrock", "indie",
        "indie rock", "grunge", "lo fi", "garage",
    ),
    "Blues": ("blues", "blues rock"),
    "Classical": ("classical", "modern classic", "modern classical"),
    "Electronic": (
        "electronic", "electro", "electronica", "dance", "house", "trance",
        "progressive trance", "techno", "idm", "club",
    ),
    "Experimental": ("experimental", "avantgarde", "avant garde"),
    "Folk & Country": ("folk", "country", "folk world & country"),
    "Hard Rock": ("hard rock", "shred"),
    "Hip Hop": ("hip hop", "rap"),
    "Industrial": ("industrial", "industrial rock"),
    "Jazz": (
        "jazz", "bebop", "bop", "hard bop", "smooth jazz", "swing",
        "bossa nova", "fusion", "soul jazz", "jazz funk", "джаз",
    ),
    "Metal": ("metal", "heavy metal", "thrash metal", "speed metal"),
    "New Wave & Darkwave": ("new wave", "darkwave"),
    "Pop": ("pop",),
    "Punk": ("punk", "punk rock", "horror punk"),
    "Reggae & Ska": (
        "reggae", "roots reggae", "modern reggae", "ska", "ragga",
        "dancehall", "dance hall", "dub",
    ),
    "Rock": (
        "rock", "classic rock", "guitar rock", "acoustic rock", "blues rock",
        "progressive rock", "рок",
    ),
    "Rock & Roll": ("rock & roll", "rock and roll", "rock n roll", "рок 50 х"),
    "Soul & Funk": (
        "soul", "funk", "disco", "boogie", "motown", "r&b", "afrobeat",
        "soul jazz", "jazz funk",
    ),
    "Soundtrack": (
        "soundtrack", "soundtracks", "score", "stage & screen", "game",
        "bandes originales de films",
    ),
    "World": ("world",),
    # Tags that say nothing about the music. The first one is what the SR11
    # shows for "unknown style".
    UNKNOWN: ("未知风格", "genre", "other", "unknown", "non music"),
}

_LOOKUP = {}
for _group, _names in _GROUPS.items():
    for _name in _names:
        _LOOKUP.setdefault(_name, []).append(_group)

_SEPARATORS = re.compile(r"[/,;|]|\s-\s")


def _fold(value: str) -> str:
    value = unicodedata.normalize("NFKC", value).casefold()
    return " ".join(re.sub(r"[-._]", " ", value).split())


def genre_groups(tag: Optional[str]) -> Tuple[str, ...]:
    """Return the sorted browsing groups of one exact genre tag."""
    if not tag or not tag.strip():
        return (UNKNOWN,)
    whole = _LOOKUP.get(_fold(tag))
    if whole:
        return tuple(sorted(whole))
    found = set()
    for part in _SEPARATORS.split(tag):
        # "World, & Country" leaves a loose "&" in front of a name.
        part = part.strip().lstrip("&").strip()
        if not part:
            continue
        found.update(_LOOKUP.get(_fold(part)) or (part,))
    return _without_unknown(found)


def combined_groups(tags: Iterable[Optional[str]]) -> Tuple[str, ...]:
    """Groups of several tags, such as every track of one album."""
    found = set()
    for tag in tags:
        found.update(genre_groups(tag))
    return _without_unknown(found)


def _without_unknown(found) -> Tuple[str, ...]:
    known = set(found) - {UNKNOWN}
    return tuple(sorted(known)) if known else (UNKNOWN,)
