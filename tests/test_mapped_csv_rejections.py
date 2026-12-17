"""The user-mapped tabular importer's rejections (audit COD-5): a bad mapping or an odd file gives a plain `UserError`.

Every value is synthetic. The "Guards" comments name the line in `sources.py` whose removal the test notices.
"""

from __future__ import annotations

import pytest

from diagnoser import sources
from diagnoser.errors import UserError

LABS = {"layout": "labs", "test": "Test", "value": "Value", "unit": "Unit", "collected_at": "Date", "date_format": "%Y-%m-%d"}
WIDE = {"layout": "wide", "date": "Day", "date_format": "%Y-%m-%d", "metrics": {"Mass": {"metric": "weight", "unit": "kg"}}}
LONG = {"layout": "long", "date": "Day", "metric": "Kind", "value": "Value", "unit": "Unit", "date_format": "%Y-%m-%d"}


def _spec(base, **changes):
    out = dict(base)
    for k, v in changes.items():
        if v is None:
            out.pop(k, None)
        else:
            out[k] = v
    return out


# ---- names ----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "profile, source, text",
    [
        ("Pa", "synth-labs", "invalid profile token"),  # Guards: the PROFILE check in mapping_path
        ("pa", "Synth_Labs", "lowercase slug"),  # Guards: the SLUG check
        ("pa", "garmin", "built-in importer"),  # Guards: the RESERVED_SOURCES check
    ],
)
def test_mapping_path_rejects_bad_names(tmp_path, profile, source, text):
    with pytest.raises(UserError, match=text):
        sources.mapping_path(tmp_path, profile, source)


# ---- the mapping itself ---------------------------------------------------------------------


@pytest.mark.parametrize(
    "spec, text",
    [
        ("not a table", "must be a table"),  # Guards: the isinstance(spec, dict) check
        (_spec(LABS, layout="grid"), "`layout` must be one of"),  # Guards: the LAYOUTS check
        (_spec(LABS, delimiter="#"), "`delimiter` must be"),  # Guards: the _DELIMITERS check
        (_spec(LABS, decimal=";"), "`decimal` must be"),  # Guards: the decimal check
        (_spec(LABS, encoding="latin-9"), "`encoding` must be one of"),  # Guards: the _ENCODINGS check
        (_spec(LABS, footer_lines=-1), "non-negative integer"),  # Guards: the footer_lines check
        (_spec(LABS, footer_lines=True), "non-negative integer"),  # Guards: its bool exclusion
        (_spec(LABS, date_format=None), "`date_format` is required"),  # Guards: _check_date_format blank branch
        (_spec(LABS, date_format="%d/%m/%y"), "4-digit year"),  # Guards: the %y check
        (_spec(LABS, test=None), "requires `test`"),  # Guards: the labs required-column loop
        (_spec(LABS, unit=""), "`unit` must be a non-empty string"),  # Guards: the optional-column check
        (_spec(LABS, low="Lo"), "`low` and `high` must be given together"),  # Guards: the low/high pairing
        (_spec(LABS, range="Ref", low="Lo", high="Hi"), "not both"),  # Guards: the range vs low/high check
        (_spec(WIDE, date=None), "requires `date`"),  # Guards: the wide date check
        (_spec(WIDE, metrics={}), "requires `metrics`"),  # Guards: the wide metrics check
        (_spec(WIDE, metrics={"Day": {"metric": "weight", "unit": "kg"}}), "can't also be a metric"),  # Guards: the date/metric clash
        (_spec(WIDE, metrics={"": {"metric": "weight", "unit": "kg"}}), "non-empty string"),  # Guards: the _metric_spec column-name check
        (_spec(WIDE, metrics={"Mass": {"metric": "weight"}}), "needs `metric` and `unit`"),  # Guards: _metric_spec shape check
        (_spec(WIDE, metrics={"Mass": {"metric": "weight", "unit": "kg", "colour": "x"}}), "unknown key"),  # Guards: _metric_spec extra keys
        (_spec(WIDE, metrics={"Mass": {"metric": "weight", "unit": "kg", "vendor": "yes"}}), "`vendor` must be true or false"),  # Guards: the vendor bool check
        (_spec(WIDE, metrics={"Mass": {"metric": "Bad Name", "unit": "pts", "vendor": True}}), "lowercase letters"),  # Guards: the vendor name check
        (_spec(WIDE, per_day="median"), "`per_day` must be one of"),  # Guards: the wide per_day check
        (_spec(LONG, metric=None), "requires `metric`"),  # Guards: the long required-column loop
        (_spec(LONG, metric_names={}), "non-empty table"),  # Guards: the metric_names shape check
        (_spec(LONG, metric_names={"Mass": "not_a_metric"}), "unknown metric"),  # Guards: the metric_names value check
        (_spec(LONG, per_day="median"), "`per_day` must be one of"),  # Guards: the long per_day check
    ],
)
def test_validate_table_spec_rejects(spec, text):
    with pytest.raises(UserError, match=text):
        sources.validate_table_spec(spec)


def test_validate_table_spec_accepts_the_good_specs():
    for spec in (LABS, WIDE, LONG):
        assert sources.validate_table_spec(spec)["layout"] == spec["layout"]


@pytest.mark.parametrize(
    "toml_text, text",
    [
        ("layout = [", "can't be read"),  # Guards: the TOMLDecodeError handler in load_profile_tables
        ("source = 'x'\n", "expected `tables` or `layout`"),  # Guards: the else branch of _tables_from_data
        ("[tables]\n", "non-empty table"),  # Guards: the empty-tables check
    ],
)
def test_load_profile_tables_rejects_bad_mapping_files(tmp_path, toml_text, text):
    path = sources.mapping_path(tmp_path, "pa", "synth-labs")
    path.parent.mkdir(parents=True)
    path.write_text(toml_text, encoding="utf-8")
    with pytest.raises(UserError, match=text):
        sources.load_profile_tables(tmp_path, "pa")


# ---- the file --------------------------------------------------------------------------------


def _table(spec=LABS):
    return sources.SourceTable(
        profile="pa", source="synth-labs", name="synth-labs", layout=spec["layout"],
        spec=sources.validate_table_spec(spec), mapping_id="synth-labs", mapping_hash="0" * 12,
    )


def _file(tmp_path, content, name="export.csv"):
    path = tmp_path / name
    path.write_bytes(content if isinstance(content, bytes) else content.encode("utf-8"))
    return path


HEADER = "Test,Value,Unit,Date\n"


@pytest.mark.parametrize(
    "content, spec, text",
    [
        (b"\xff\xfe\x00\xd8\x00", LABS, "don't decode as UTF-8"),  # Guards: the auto-decode failure in _decode_file
        (b"Test,Value\xff,Unit,Date\n", _spec(LABS, encoding="utf-8"), "don't decode as utf-8"),  # Guards: the fixed-encoding failure
        ("Name,Result\nTSH,2.1\n", LABS, "header columns not found"),  # Guards: the `found is None` check
        (HEADER, LABS, "no data rows after header"),  # Guards: the end_idx <= header_line check
        (HEADER + "TSH,2.1,mIU/L,2026-01-10\n", _spec(LABS, footer_lines=1), "no data rows after header"),  # Guards: the footer subtraction
        (HEADER + "\n\n", LABS, "no data rows"),  # Guards: blank-line skip and the empty-rows check
        (HEADER + 'TSH,2.1,mIU/L,"2026-01-10\nExported by Synthlab\n', _spec(LABS, footer_lines=1),
         "line 2 has a quoted cell that isn't closed"),  # Guards: a quote still open at the footer cut
        (HEADER + 'TSH,2.1,mIU/L,2026-01-10\nTSH,2.2,"mIU/L,2026-02-10\n', LABS,
         "line 3 has a quoted cell that isn't closed"),  # Guards: a quote still open at the end of the file
        (HEADER + "TSH,2.1,mIU/L\n", LABS, "line 2 has 3 cell"),  # Guards: the cell-count check
        (HEADER + ",2.1,mIU/L,2026-01-10\n", LABS, "line 2 has no test name"),  # Guards: the blank test-name check
        (HEADER + "TSH,2.1,mIU/L,\n", LABS, "blank collection date"),  # Guards: _parse_date blank branch
        (HEADER + "TSH,2.1,mIU/L,10 Jan\n", LABS, "unreadable date"),  # Guards: _parse_date strptime failure
        (
            "Test,Value,Date,Lo,Hi\nTSH,2.1,2026-01-10,0.4x,4.0\n",
            _spec(LABS, unit=None, low="Lo", high="Hi"),
            "unreadable reference bound",
        ),  # Guards: the lo_bad / hi_bad check
    ],
)
def test_parse_labs_file_rejects(tmp_path, content, spec, text):
    with pytest.raises(UserError, match=text):
        sources.parse_labs_file(_file(tmp_path, content), _table(spec))


def test_a_good_file_still_parses(tmp_path):
    rows, checks, _enc, total, latest = sources.parse_labs_file(
        _file(tmp_path, HEADER + "\nTSH,2.1,mIU/L,2026-01-10\n"), _table(), today="2026-12-01"
    )
    assert [r["analyte_raw"] for r in rows] == ["TSH"] and total == 3 and latest == "2026-01-10"


def test_a_quoted_cell_closed_over_lines_before_the_footer_still_parses(tmp_path):
    content = HEADER + 'TSH,2.1,"mIU/\nL",2026-01-10\nExported by Synthlab\n'
    rows, *_ = sources.parse_labs_file(_file(tmp_path, content), _table(_spec(LABS, footer_lines=1)), today="2026-12-01")
    assert [r["analyte_raw"] for r in rows] == ["TSH"]


def test_matches_file_is_false_for_an_undecodable_file(tmp_path):
    # Guards: the `except (OSError, UserError)` in matches_file: a bad file isn't a match, and doesn't raise.
    assert sources.matches_file(_file(tmp_path, b"\xff\xfe\x00\xd8\x00"), _table()) is False
    assert sources.matches_file(tmp_path / "gone.csv", _table()) is False


def test_confirm_proposal_rejects_an_unknown_action(tmp_path):
    # Guards: the action check in confirm_proposal.
    with pytest.raises(UserError, match="confirm or reject"):
        sources.confirm_proposal(tmp_path, "pa", "synth-labs", "maybe", "desktop")
