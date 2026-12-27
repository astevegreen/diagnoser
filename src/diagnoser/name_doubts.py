"""Asking about a medicine name that may be wrong, at entry and on the list (owner, 26 Dec 2026: "users need to be prompted
and guided towards fixing inputs to be correct").

Medications asks "Is this name right?" about an entry when:

- a word of its name is one typing slip from a usual medicine's name, and isn't one itself (`medicine_lines`' list, and the medicine
  names of the drafted safety rules);
- a paper the entry was answered with names it with no word in common;
- the stored name lookup found nothing for it (a prescription or over-the-counter medicine; a vitamin or supplement often
  has no entry there). With the lookup off there is nothing stored, so this one never asks.

It offers and asks: it never changes a name by itself, and it reads only local data, with no lookup of its own. "The name
is right" (`regimen_name_kept`: `item_id`, `name`) is said once for a name on a profile, and that name isn't asked about
again; a new name is. An older version doesn't read the event kind, so to it nothing changes.
"""

from __future__ import annotations

import re
from functools import lru_cache
from pathlib import Path

from diagnoser import events, rxnorm, safety_drafts
from diagnoser.medicine_lines import _FORM, _UNITS, _USUAL_NAMES, _name_words, _plain, _usual
from diagnoser.regimen import fold_name

KEPT = "regimen_name_kept"
_NOT_LOOKED_UP = ("vitamin", "supplement")  # kinds the medicine lookup often has nothing for


@lru_cache(maxsize=1)
def known() -> frozenset[str]:
    """The usual medicine names a word is set beside: `medicine_lines`' list and the drafted rules' medicine names."""
    words = set(_USUAL_NAMES)
    for d in safety_drafts.DRAFTS:
        for name in [*(n for c in d.clauses for n in c.drugs), *(d.signal.ingredients if d.signal else ())]:
            words.update(_name_words(name))
    return frozenset(w for w in words if len(w) > 3)


# Right names one slip from a usual one that means something else, or the same medicine's other spelling: never asked about.
_RIGHT = frozenset("inulin mesalazine".split())


def _known_word(word: str) -> bool:
    return word in known() or word in _RIGHT or bool(_usual([word]))


def _one_slip(a: str, b: str) -> bool:
    """Whether two different words are one typing slip apart: a letter added, dropped or changed, or two side by side swapped."""
    if a == b or abs(len(a) - len(b)) > 1:
        return False
    if len(a) == len(b):
        diff = [i for i in range(len(a)) if a[i] != b[i]]
        return len(diff) == 1 or (len(diff) == 2 and diff[1] == diff[0] + 1 and a[diff[0]] == b[diff[1]] and a[diff[1]] == b[diff[0]])
    short, long_ = sorted((a, b), key=len)
    return any(long_[:i] + long_[i + 1:] == short for i in range(len(long_)))


@lru_cache(maxsize=4096)
def close_to(word: str) -> str | None:
    """The usual name a word may be a typing slip of, or None when it is one itself or one slip from none. Only one slip
    counts: two medicines' names can be two letters apart (digoxin and digitoxin), and one that holds another (venlafaxine
    in desvenlafaxine) is never taken for it."""
    if len(word) < 5 or _known_word(word):
        return None
    near = sorted(k for k in known() if _one_slip(word, k) and k not in word and word not in k)
    return near[0] if len(near) == 1 else None


_NOT_NAME = re.compile(rf"(?:{_FORM}|{'|'.join(p for p, _u in _UNITS)}|inhalers?|creams?|ointments?|gels?|solution|syrup|suspension|liquid|oral|orally|by|mouth|once|twice|daily|po)")


def _bare(printed: str) -> str | None:
    """A paper's line as a name to offer: its words up to the strength, form or anything after, as printed. None when the
    line starts with no name (a strength first), so no dose ever goes into a name by one press."""
    kept = []
    for token in printed.split():
        word = token.strip(".,;:()[]")
        if not word or word[0].isdigit() or token[0] in "([" or _NOT_NAME.fullmatch(_plain(word)):
            break
        kept.append(word if token.endswith((",", ";", ":")) or token.startswith("(") else token.rstrip(".,;:"))
        if token.endswith((",", ";", ":")):
            break
    return " ".join(kept) or None


def _swap(name: str, word: str, usual: str) -> str:
    """The name with that word put as the usual name, its first letter's case kept."""
    def put(m: re.Match) -> str:
        return (usual[:1].upper() + usual[1:]) if m.group(0)[:1].isupper() else usual
    return re.sub(r"[^\W_]+", lambda m: put(m) if _plain(m.group(0)) == word else m.group(0), name)


def kept(root: Path, profile: str) -> set[str]:
    """The names said to be right on this profile, folded."""
    return {fold_name(ev["name"]) for _p, ev in events.read(root, (KEPT,), profile) if isinstance(ev.get("name"), str) and ev["name"].strip()}


def doubts(root: Path, profile: str, items: dict[str, dict], papers: list | None = None) -> dict[str, dict]:
    """item_id -> what Medications asks about its name: `why` (plain sentences), `suggest` (a name to offer, or None)."""
    said_right = kept(root, profile)
    from_papers: dict[str, list] = {}
    for p in papers or ():
        for line in p.lines:
            if line.item_id and not line.waiting and line.status != "same":
                from_papers.setdefault(line.item_id, []).append((p, line))
    out = {}
    for item_id, item in items.items():
        name = item["name_entered"]
        if item.get("profile") != profile or fold_name(name) in said_right:
            continue
        words = _name_words(name)
        why, suggest = [], None
        for w in words:
            if (usual := close_to(w)) is not None:
                why.append(f"{w} is close to {usual}, a usual medicine's name.")
                suggest = suggest or _swap(name, w, usual)
        ours = {x for n in (name, *item.get("former_names", ())) for x in _name_words(n)}
        for p, line in from_papers.get(item_id, ()):
            if ours and not ours & set(_name_words(line.name)):
                why.append(f"Its paper{f' of {p.day}' if p.day else ''} says {line.name}.")
                suggest = suggest or _bare(line.name)
                break
        if item.get("kind") not in _NOT_LOOKED_UP and not any(_known_word(w) for w in words) and rxnorm.cached(root, name) == []:
            why.append("The name lookup found nothing for it.")
        if why:
            out[item_id] = {"item": item, "why": why, "suggest": suggest if suggest and fold_name(suggest) != fold_name(name) else None}
    return out
