"""The drug-signal table: known links between an ingredient and an effect (PLAN §5.2, §5.3).

`TABLE` is the curated table in the repo, with a source cited for each entry.
**Which links it holds, how they read and what they cite is the owner's call
(medical), so it is empty.** The entries the owner accepts on the page, for one
person at a time, are in the event files and matched by
`safety_rules.signal_hits`, beside this table. An entry is a `Signal`; it can't be made without
a source. `hits` matches it against medication items by RxCUI or by
ingredient name (case and spacing ignored), and says nothing more: whether a
hit matters for an issue is for the differential and the clinician.
"""

from __future__ import annotations

from dataclasses import dataclass


def fold(name: str) -> str:
    return " ".join(str(name).split()).casefold()


@dataclass(frozen=True)
class Signal:
    signal_id: str
    ingredients: frozenset[str]  # ingredient names
    effect: str  # the owner's wording
    source: str  # the citation
    rxcuis: frozenset[str] = frozenset()
    loincs: frozenset[str] = frozenset()  # the tests it interferes with, when the effect is on an assay

    def __post_init__(self) -> None:
        if not (self.signal_id.strip() and self.effect.strip() and self.source.strip()):
            raise ValueError("a signal needs an id, an effect and a source")
        if not (self.ingredients or self.rxcuis):
            raise ValueError("a signal needs an ingredient")


# The owner's entries (medical; PLAN §5.2 names the subjects, not the entries). Empty: drafts are accepted per person on `/safety`.
TABLE: tuple[Signal, ...] = ()


def hits(items: list[dict], table: tuple[Signal, ...] | None = None) -> list[dict]:
    """One row per (signal, item) match. An item is `{"item_id", "ingredients": [{"name", "rxcui"}]}`."""
    out = []
    for s in TABLE if table is None else table:
        names = {fold(n) for n in s.ingredients}
        for item in items:
            if any((i.get("rxcui") and i["rxcui"] in s.rxcuis) or any(fold(n) in names for n in (i["name"], *i.get("aka", ()))) for i in item["ingredients"]):
                out.append({"signal_id": s.signal_id, "item_id": item["item_id"], "effect": s.effect, "source": s.source,
                            "loincs": sorted(s.loincs)})
    return out
