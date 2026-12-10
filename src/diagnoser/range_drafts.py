"""Drafted set ranges: the starter table the owner accepts ranges from (PLAN §6.5; owner, 8 Dec 2026).

Each `Draft` is one range as an official US guideline body or US lab-standards body states it: the numbers and
the bound rule, and the citation (body, document, year, URL, locator), never the guideline's text. A draft does
nothing until the owner accepts it on the page for a profile; the accepted range is copied into an event, so a
later edit here never changes it silently. The table is a Python tuple, as `normalize.UNITS` is, because the
pre-commit guard blocks `.csv`, `.tsv` and `.jsonl`.

**Which ranges, their numbers and their conditions are medical.** An agent drafts them from public sources in a
later step, reviewed in a pull request; until then `DRAFTS` is empty. A draft can't be made without its source,
in its test's standard unit, with its conditions in the owner's vocabularies (`set_ranges`).
"""

from __future__ import annotations

import dataclasses
import hashlib
import json
import math
import re
from dataclasses import dataclass

from diagnoser import normalize, set_ranges

_SLUG = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")


@dataclass(frozen=True)
class Draft:
    draft_id: str  # stable, "rd-<loinc>-<slug>"; re-accepting the same id replaces
    loinc: str
    unit: str  # must equal normalize.UNITS[loinc][0]
    low: float | None
    high: float | None
    low_inclusive: bool = True
    high_inclusive: bool = True  # as the source states it ("<100" -> 100, False)
    kind: str = "reference"  # one of set_ranges.KINDS
    age_min: int | None = None  # completed years, inclusive
    age_max: int | None = None  # completed years, exclusive (40-49 == 40..50)
    sex: str | None = None  # "female" | "male" | None (any)
    pregnancy: str | None = None  # from set_ranges.PREGNANCY_VALUES (the owner's vocabulary)
    menopause: str | None = None  # from set_ranges.MENOPAUSE_VALUES (the owner's vocabulary)
    fasting: bool | None = None
    region: str = "US"
    body: str = ""  # the guideline or standards body
    document: str = ""
    source_year: int = 0
    source_url: str = ""
    locator: str = ""  # table / section / recommendation number
    note: str = ""

    def __post_init__(self) -> None:
        if not normalize.loinc_ok(self.loinc) or self.loinc not in normalize.UNITS:
            raise ValueError("a draft needs a well-formed LOINC code that the unit table knows")
        if self.unit != normalize.UNITS[self.loinc][0]:
            raise ValueError("a draft's unit must be its test's standard unit in the unit table")
        prefix = f"rd-{self.loinc}-"
        if not (isinstance(self.draft_id, str) and self.draft_id.startswith(prefix) and _SLUG.fullmatch(self.draft_id[len(prefix):])):
            raise ValueError("a draft's id is rd-<loinc>-<slug>")
        if not (_text(self.body) and _text(self.document) and _count(self.source_year) and self.source_year > 0):
            raise ValueError("a draft needs its source: the body, the document and the year")
        if self.kind not in set_ranges.KINDS:
            raise ValueError(f"a draft's kind is one of {', '.join(set_ranges.KINDS)}")
        if any(b is not None and not _number(b) for b in (self.low, self.high)):
            raise ValueError("a draft's bounds are numbers")
        if not (isinstance(self.low_inclusive, bool) and isinstance(self.high_inclusive, bool)):
            raise ValueError("a draft's bound rules are true or false")
        numbers = self.low is not None or self.high is not None
        if self.kind in set_ranges.NUMBERLESS_KINDS and numbers:
            raise ValueError(f"a {self.kind} draft carries no numbers")
        if self.kind not in set_ranges.NUMBERLESS_KINDS and not numbers:
            raise ValueError(f"a {self.kind} draft needs a low or a high")
        if self.low is not None and self.high is not None and (
            self.low > self.high or (self.low == self.high and not (self.low_inclusive and self.high_inclusive))
        ):
            raise ValueError("a draft's low must be below its high")
        if any(a is not None and not (_count(a) and a >= 0) for a in (self.age_min, self.age_max)):
            raise ValueError("a draft's ages are whole years")
        if self.age_min is not None and self.age_max is not None and self.age_min >= self.age_max:
            raise ValueError("a draft's age band must end after it starts")
        if self.sex is not None and self.sex not in set_ranges.SEXES:
            raise ValueError(f"a draft's sex is one of {', '.join(set_ranges.SEXES)}, or none for any")
        if self.pregnancy is not None and self.pregnancy not in set_ranges.PREGNANCY_VALUES:
            raise ValueError("a draft's pregnancy value must come from the owner's vocabulary")
        if self.menopause is not None and self.menopause not in set_ranges.MENOPAUSE_VALUES:
            raise ValueError("a draft's menopause value must come from the owner's vocabulary")
        if self.sex == "male" and (self.pregnancy is not None or self.menopause is not None):
            raise ValueError(f"a male draft can't be conditioned on {' or '.join(set_ranges.FEMALE_ONLY)}")
        if self.fasting is not None and not isinstance(self.fasting, bool):
            raise ValueError("a draft's fasting condition is true, false or none")


def _text(x: object) -> bool:
    return isinstance(x, str) and bool(x.strip())


def _count(x: object) -> bool:
    return isinstance(x, int) and not isinstance(x, bool)


def _number(x: object) -> bool:
    return isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x)


DRAFTS: tuple[Draft, ...] = ()  # drafted from public sources in its own step, reviewed in a pull request

CHANGEABLE = ("low", "high", "low_inclusive", "high_inclusive")  # what the owner may change as a draft is accepted


def draft_hash(draft: Draft) -> str:
    """A short hash of every field of the draft. The accepted range's event keeps it, so the page can say the draft
    changed since."""
    body = json.dumps(dataclasses.asdict(draft), sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(body.encode("utf-8")).hexdigest()[:16]


def accepted(draft: Draft, **changes: float | bool | None) -> dict:
    """The range `set_ranges.accept` records for a draft: as written, or with the owner's numbers and bound rules
    (`CHANGEABLE`). It keeps the draft's id, conditions and citation, the draft's hash, and whether the owner changed
    it, so it is labelled "changed by you"."""
    if set(changes) - set(CHANGEABLE):
        raise ValueError(f"only a draft's {', '.join(CHANGEABLE)} can be changed as it is accepted")
    values = {k: changes.get(k, getattr(draft, k)) for k in CHANGEABLE}
    return {
        "range_id": draft.draft_id, "based_on": draft.draft_id, "draft_hash": draft_hash(draft),
        "loinc": draft.loinc, "unit": draft.unit, **values, "kind": draft.kind,
        "conditions": {k: getattr(draft, k) for k in set_ranges.CONDITION_KEYS},
        "body": draft.body, "document": draft.document, "source_year": draft.source_year, "source_url": draft.source_url,
        "changed": any(values[k] != getattr(draft, k) for k in CHANGEABLE),
    }
