"""Which way a lab's printed mark says a result is: high, low, or neither. One list for the brief and the marks on Home (`lab_marks`).

Only what was printed counts. A mark whose direction is unclear ("H/L", "High normal", "Abnormal") says neither, and nothing is
worked out from a range here: the brief does that apart, for a result with no mark (`brief._way`)."""

from __future__ import annotations

import re
import unicodedata

_WAYS = {"hi": "high", "high": "high", "elevated": "high", "lo": "low", "low": "low"}
# H, HH, HHH, and HU for "high, upper"; the same for L.
_REPEATED = re.compile(r"(h+|l+)u?")
# Not the hollow △ and ▽, which some labs print for a change since the last test.
_SIGNS = str.maketrans({**dict.fromkeys("↑⇑⇈⬆▲🔺", " high "), **dict.fromkeys("↓⇓⇊⬇▼🔻", " low ")})
# Words a lab prints with "high" or "low" that leave it high or low. Any other word ("high normal", "high risk") may not.
# "A" (abnormal) and "C" (critical) are how a lab shortens two of them beside an H or an L.
_STRONGER = frozenset({"critical", "critically", "crit", "c", "very", "extremely", "abnormal", "abnormally", "a", "panic", "alert", "flag"})
# "Above high normal", "Below lower panic limits", "Below reference": past the bound it names. "Above low normal" is past neither, so it
# says nothing.
_PAST = re.compile(r"(?:above (?:high |upper )?|below (?:low |lower )?)(?:normal|reference|(?:(?:normal|panic|reference) )?(?:range|limits?))")
_OUT = "out of range"


def _one(word: str) -> str | None:
    if word in _WAYS:
        return _WAYS[word]
    found = _REPEATED.fullmatch(word)
    return ("high" if found.group(1)[0] == "h" else "low") if found else None


def way(flag) -> str | None:
    """"high" or "low" as the printed mark says it; None when it says neither, or both."""
    if not isinstance(flag, str):
        return None
    said = re.sub(r"[\W_]+", " ", unicodedata.normalize("NFKC", flag).casefold().translate(_SIGNS)).strip()
    if _PAST.fullmatch(said):
        return "high" if said.startswith("above") else "low"
    words = said.removesuffix(f" {_OUT}").removeprefix(f"{_OUT} ").split()
    ways = {_one(w) for w in words} - {None}
    return ways.pop() if len(ways) == 1 and all(_one(w) or w in _STRONGER for w in words) else None
