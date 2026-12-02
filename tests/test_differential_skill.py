"""The /differential prompt names the keys and the kinds that `record-differential` takes (PLAN §5.3)."""

import inspect
import re
from pathlib import Path

from diagnoser import differential_record as rec
from diagnoser import differentials as dx

SKILL = (Path(__file__).parents[1] / ".claude" / "skills" / "differential" / "SKILL.md").read_text(encoding="utf-8")


def test_the_json_in_the_prompt_has_exactly_the_keys_the_command_takes():
    shown = set(re.findall(r'"(\w+)"', SKILL.split("```")[1]))
    taken = set()
    for f in (rec.validate, rec.check_review, rec.resolve, rec.check_exclusions):
        for keys in re.findall(r"_keys\(\w+, \(([^)]*)\)", inspect.getsource(f)):
            taken |= set(re.findall(r'"(\w+)"', keys))
    assert shown | {"ref", "pmid"} == taken and len(taken) > 20


def test_the_prompt_names_every_kind_and_only_the_owner_starts_it():
    assert all(f"`{kind}`" in SKILL for kind in dx.EVIDENCE_KINDS)
    assert "disable-model-invocation: true" in SKILL.split("---")[1]
    assert "possibilities to discuss with a clinician, never a diagnosis" in SKILL and 'ask your prescriber about X' in SKILL
    assert rec.FILTERING_NOTE in SKILL
