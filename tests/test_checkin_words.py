"""The person's own words first: a check-in's character and triggers chips on the Issues page, and the phone Form's
choices, start with the words already used, most used first, then the body system's suggestions (owner, 10 Dec 2026)."""

import json
import re
from html import unescape

from dx_scenario import ISSUE, put, scenario, stamp
from test_issues import _client

from diagnoser import checkin_form, history_form, issues, phone
from diagnoser.fixtures import EMAIL, MRN
from diagnoser.scrub import MASK

OTHER = "is-00000002"
MSK = history_form.BY_KEY["msk"]  # the scenario's issue has no body system, so it checks in as joints and muscles


def checkin(fx, days, profile="pa", issue_id=ISSUE, **fields):
    put(fx, issues.CHECKIN, stamp(days), profile, issue_id=issue_id, severity=3, **fields)


def chips(html: str, issue_id: str, field: str) -> list[str]:
    return [unescape(v) for v in re.findall(rf'data-chip-target="chk-{issue_id}-{field}" data-chip-mode="append" data-chip-value="([^"]*)"', html)]


def choices(fx) -> dict:
    return json.loads(phone.write_choices(fx.data_root).read_text(encoding="utf-8"))


# ---- the words ---------------------------------------------------------------------------------------------


def test_a_field_splits_into_words_as_the_chips_join_them():
    assert checkin_form.split_words("burning,  Stabbing   pain ,, ") == ["burning", "Stabbing pain"]
    assert checkin_form.split_words(None) == checkin_form.split_words("") == checkin_form.split_words(" , ") == []


def test_the_most_used_words_come_first_then_the_most_recent():
    cs = [{"character": "aching, Zapping"}, {"character": "ZAPPING, zapping"}, {"character": "pins"}, {"character": "Throb"}]
    # "zapping" is in two check-ins (counted once in each) and spelled as last typed; the rest tie, the newest first
    assert checkin_form.past_words(cs, "character") == ["zapping", "Throb", "pins", "aching"]


def test_at_most_eight_words_and_none_masked_or_too_long():
    many = [{"triggers": f"word{n}"} for n in range(12)]
    assert checkin_form.past_words(many, "triggers") == [f"word{n}" for n in range(11, 3, -1)] and checkin_form.WORDS_SHOWN == 8
    long = "x" * (history_form.ANSWER_MAX + 1)
    assert checkin_form.past_words([{"character": f"{MASK} at night, ok, {long}"}], "character") == ["ok"]
    assert checkin_form.past_words([{"character": "ok, kept"}], "character", keep=lambda w: w != "ok") == ["kept"]


def test_the_suggestions_follow_without_the_words_already_there():
    got = checkin_form.with_own_words(["Burning", "zapping"], MSK.character)
    assert got == ["Burning", "zapping", *(c for c in MSK.character if c != "burning")]
    assert checkin_form.with_own_words([], MSK.triggers) == list(MSK.triggers)


# ---- the Issues page ------------------------------------------------------------------------------------------


def test_the_page_offers_this_issues_own_words_first(fx):
    scenario(fx)  # one check-in of "burning", 60 days ago
    checkin(fx, 50, character="Zapping, Burning", triggers="cold mornings, Stairs")
    checkin(fx, 40, character="zapping")
    put(fx, issues.REPORTED, stamp(45), issue_id=OTHER, issue="Right zindle pain", body_system="gut")
    checkin(fx, 30, issue_id=OTHER, character="elsewhere")
    put(fx, issues.REPORTED, stamp(45), "pb", issue_id=ISSUE, issue="Their zindle")
    checkin(fx, 30, "pb", character="theirs")
    html = _client(fx).get("/issues?profile=pa").text
    assert chips(html, ISSUE, "character") == ["zapping", "Burning", *(c for c in MSK.character if c != "burning")]
    assert chips(html, ISSUE, "triggers") == ["cold mornings", "Stairs", *(t for t in MSK.triggers if t != "stairs")]
    gut = history_form.BY_KEY["gut"]
    assert chips(html, OTHER, "character") == ["elsewhere", *gut.character]
    assert chips(html, OTHER, "triggers") == list(gut.triggers)
    assert "theirs" not in html
    assert html.count("Your words from earlier check-ins come first") == 3  # both fields here, and the other issue's character


def test_an_issue_without_check_ins_shows_its_systems_suggestions_only(fx):
    put(fx, issues.REPORTED, stamp(5), issue_id=OTHER, issue="Right zindle pain", body_system="gut")
    html = _client(fx).get("/issues?profile=pa").text
    gut = history_form.BY_KEY["gut"]
    assert chips(html, OTHER, "character") == list(gut.character) and chips(html, OTHER, "triggers") == list(gut.triggers)
    assert "Your words from earlier check-ins" not in html


# ---- the phone Form ---------------------------------------------------------------------------------------------


def test_the_phone_choices_put_the_profiles_own_words_first(fx):
    scenario(fx)
    checkin(fx, 50, character="Zapping, Burning", triggers="cold mornings")
    put(fx, issues.REPORTED, stamp(45), issue_id=OTHER, issue="Right zindle pain", body_system="gut")
    checkin(fx, 30, issue_id=OTHER, character="zapping, cramping")
    put(fx, issues.REPORTED, stamp(45), issue_id="is-00000003", issue="Old zindle pain")
    checkin(fx, 20, issue_id="is-00000003", character="long gone")
    put(fx, issues.CLOSED, stamp(10), issue_id="is-00000003")
    put(fx, issues.REPORTED, stamp(45), "pb", issue_id=ISSUE, issue="Their zindle")
    checkin(fx, 30, "pb", character="theirs")
    data = choices(fx)
    suggested = history_form.checkin_choices(["gut", None])
    pa = data["checkin"]["profiles"]["pa"]
    assert pa["character"] == ["zapping", "Burning", "cramping", *(c for c in suggested["character"] if c not in ("burning", "cramping"))]
    assert pa["triggers"] == ["cold mornings", *suggested["triggers"]]
    assert "long gone" not in json.dumps(data)  # a closed issue's words aren't offered
    assert data["checkin"]["profiles"]["pb"]["character"][0] == "theirs"
    assert all(len(v) == len({w.casefold() for w in v}) for p in data["checkin"]["profiles"].values() for v in p.values())


def test_a_word_holding_an_identifier_or_a_mask_never_reaches_the_phone(fx):
    scenario(fx)
    checkin(fx, 50, character=f"stabbing, seen by {MRN}, mail {EMAIL}, {MASK}, {MASK} again, call 555-201-3344")
    data = choices(fx)
    assert data["checkin"]["profiles"]["pa"]["character"][:2] == ["stabbing", "burning"]
    text = json.dumps(data)
    assert MRN not in text and EMAIL not in text and MASK not in text and "555" not in text


def test_without_a_usable_identities_list_the_phone_gets_the_suggestions_only(fx):
    scenario(fx)
    checkin(fx, 50, character="zapping")
    (fx.data_root / "private" / "identities.json").write_text("{not json", encoding="utf-8")
    data = choices(fx)
    assert data["checkin"]["profiles"]["pa"] == history_form.checkin_choices([None])


def test_at_most_eight_own_words_go_to_the_phone(fx):
    scenario(fx)
    checkin(fx, 50, triggers=", ".join(f"trigger {n}" for n in range(12)))
    own = [w for w in choices(fx)["checkin"]["profiles"]["pa"]["triggers"] if w.startswith("trigger ")]
    assert len(own) == checkin_form.WORDS_SHOWN
