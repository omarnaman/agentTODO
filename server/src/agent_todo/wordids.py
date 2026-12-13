"""Three-word list identifiers such as ``amber-falcon-river``.

Words come from the EFF short wordlist (CC-BY 3.0), filtered to lowercase a-z and
with a few words removed. About 1,240 words gives roughly 1.9e9 IDs: easy to say
and type, effectively collision-free on a LAN, but NOT secret.
"""

from __future__ import annotations

import re
import secrets
from functools import lru_cache
from importlib import resources

ID_RE = re.compile(r"^[a-z]+-[a-z]+-[a-z]+$")
_SEPARATORS = re.compile(r"[\s_.\-]+")


@lru_cache
def words() -> tuple[str, ...]:
    text = resources.files("agent_todo").joinpath("wordlist.txt").read_text()
    return tuple(w.strip() for w in text.splitlines() if w.strip())


@lru_cache
def word_set() -> frozenset[str]:
    return frozenset(words())


def generate() -> str:
    """Return a random ID made of three different words."""
    pool = words()
    while True:
        picked = [secrets.choice(pool) for _ in range(3)]
        if len(set(picked)) == 3:
            return "-".join(picked)


def normalize(raw: str) -> str:
    """Fold case and separators: ``' Amber Falcon_River '`` -> ``'amber-falcon-river'``."""
    return _SEPARATORS.sub("-", raw.strip().lower()).strip("-")


def is_well_formed(list_id: str) -> bool:
    return bool(ID_RE.match(list_id))


def is_from_wordlist(list_id: str) -> bool:
    return is_well_formed(list_id) and all(w in word_set() for w in list_id.split("-"))
