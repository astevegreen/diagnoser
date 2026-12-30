"""Every kind of entry the log can hold, in one list: whether it holds text somebody typed, what agents may see of it, and who
reads it (docs/architecture/checklists.md, "An event kind").

`tests/test_event_kinds.py` compares it with the code, and `tests/conftest.py` fails a test that writes a kind missing
here, or words in a kind that is said to hold none. With one list, the app could report a kind it doesn't know, from a newer
version (ARCHITECTURE 6.3); it doesn't yet."""

import re
from typing import NamedTuple

# whose words an entry can hold
TYPED = "typed"  # the person's own, such as a note, a reason or a name they gave
OTHERS = "others"  # an AI's, a paper's or a table's, never typed by the person
NO_WORDS = "none"  # ids, dates, numbers, codes and picks from a fixed list
# what agents see of it. Never what it says: `events.payload` isn't readable.
NAMED = "named"  # its id, time and kind
RENAMED = "renamed"  # the same, with the kind under a general name (`query.COPIED_AS`)
HIDDEN = "hidden"  # nothing, and no gap where it was (`query.ROWS_LEFT_OUT`)


class Kind(NamedTuple):
    words: str
    agents: str
    evidence: bool  # evidence for an AI, and the brief, are refused while the database lacks one (`evidence.WATCHED`)
    read_by: str  # the module that says what it means


KINDS: dict[str, Kind] = {
    # allergies
    "allergies_none": Kind(NO_WORDS, NAMED, True, "allergy_log"),
    "allergies_none_undone": Kind(NO_WORDS, NAMED, True, "allergy_log"),
    "allergy_added": Kind(TYPED, NAMED, True, "allergy_log"),
    "allergy_removed": Kind(NO_WORDS, NAMED, True, "allergy_log"),
    "allergy_restored": Kind(NO_WORDS, NAMED, True, "allergy_log"),
    "allergy_text_not_mine": Kind(NO_WORDS, NAMED, True, "allergy_log"),
    "allergy_text_not_mine_undone": Kind(NO_WORDS, NAMED, True, "allergy_log"),
    "allergy_import_settled": Kind(OTHERS, NAMED, True, "older_imports"),
    "skin_test_answered": Kind(NO_WORDS, HIDDEN, True, "allergy_log"),  # when one was answered would tell of it
    "skin_test_answer_undone": Kind(NO_WORDS, HIDDEN, True, "allergy_log"),
    # problems and check-ins
    "issue_reported": Kind(TYPED, NAMED, True, "issues"),
    "issue_updated": Kind(TYPED, NAMED, True, "issues"),
    "issue_closed": Kind(TYPED, NAMED, True, "issues"),
    "issue_reopened": Kind(TYPED, NAMED, True, "issues"),
    "issue_answered": Kind(TYPED, NAMED, True, "issues"),
    "issue_labs_chosen": Kind(TYPED, NAMED, True, "issues"),
    "checkin_logged": Kind(TYPED, NAMED, True, "issues"),
    "checkin_attached": Kind(NO_WORDS, NAMED, True, "issues"),
    "checkin_retracted": Kind(NO_WORDS, NAMED, True, "issues"),
    "checkin_restored": Kind(NO_WORDS, NAMED, True, "issues"),
    "clarify_proposed": Kind(OTHERS, NAMED, True, "issues"),
    "clarify_dismissed": Kind(NO_WORDS, NAMED, True, "issues"),
    "symptom_attached": Kind(NO_WORDS, NAMED, True, "issues"),
    "symptom_detached": Kind(NO_WORDS, NAMED, True, "issues"),
    "red_flag_acknowledged": Kind(NO_WORDS, NAMED, True, "redflags"),
    "diagnosis_answered": Kind(NO_WORDS, NAMED, False, "paper_diagnoses"),
    # possibilities
    "exclusion_added": Kind(TYPED, NAMED, True, "differentials"),
    "exclusion_withdrawn": Kind(TYPED, NAMED, True, "differentials"),
    "hypothesis_status": Kind(TYPED, NAMED, True, "differentials"),
    "literature_search": Kind(OTHERS, NAMED, False, "literature"),
    "owner_paper": Kind(OTHERS, NAMED, False, "literature"),
    "owner_paper_removed": Kind(NO_WORDS, NAMED, False, "literature"),
    # medicines
    "regimen_item_added": Kind(TYPED, NAMED, True, "regimen"),
    "regimen_period_started": Kind(TYPED, NAMED, True, "regimen"),
    "regimen_dose_changed": Kind(TYPED, NAMED, True, "regimen"),
    "regimen_stopped": Kind(TYPED, NAMED, True, "regimen"),
    "regimen_list_confirmed": Kind(NO_WORDS, NAMED, True, "regimen"),
    "regimen_planned": Kind(NO_WORDS, NAMED, True, "regimen"),
    "regimen_start_corrected": Kind(NO_WORDS, NAMED, True, "regimen"),
    "regimen_item_renamed": Kind(TYPED, NAMED, True, "regimen"),
    "regimen_stop_undone": Kind(NO_WORDS, NAMED, True, "regimen"),
    "regimen_entry_undone": Kind(NO_WORDS, NAMED, True, "regimen"),
    "regimen_name_kept": Kind(TYPED, NAMED, False, "name_doubts"),
    "regimen_proposed": Kind(OTHERS, NAMED, False, "regimen_propose"),
    "reconciliation_answered": Kind(TYPED, NAMED, False, "reconcile"),
    "reconciliation_units_iu": Kind(TYPED, NAMED, False, "reconcile"),
    # papers and their rows
    "document_verified": Kind(NO_WORDS, NAMED, True, "allergy_log"),
    "document_revised": Kind(NO_WORDS, NAMED, True, "rowkey"),
    "document_reopened": Kind(NO_WORDS, NAMED, False, "allergy_log"),
    "document_dismissed": Kind(TYPED, NAMED, True, "allergy_log"),
    "document_restored": Kind(TYPED, NAMED, True, "allergy_log"),  # it can repeat a dismissal's reason
    "document_note_read": Kind(NO_WORDS, NAMED, False, "note_reading"),
    "document_reading_set_aside": Kind(NO_WORDS, NAMED, False, "note_reading"),
    "paper_sent": Kind(NO_WORDS, HIDDEN, False, "sent_papers"),  # changes no answer, so no database is behind for one
    "row_dropped": Kind(NO_WORDS, NAMED, True, "rowdrop"),
    "row_confirmed": Kind(NO_WORDS, NAMED, True, "trust"),
    "row_rejected": Kind(TYPED, NAMED, True, "trust"),
    "auto_read_allowed": Kind(OTHERS, NAMED, True, "trust"),  # a lab's name
    "dedup_override": Kind(NO_WORDS, NAMED, True, "normalize"),
    "follow_up_closed": Kind(TYPED, NAMED, False, "followups"),
    "missing_record_marked": Kind(OTHERS, NAMED, False, "missing_records"),
    "fhir_spot_checked": Kind(NO_WORDS, NAMED, False, "spotcheck"),
    # lab results: codes, ranges, groups
    "map_proposed": Kind(OTHERS, NAMED, False, "mappings"),
    "map_rejected": Kind(OTHERS, NAMED, False, "mappings"),
    "map_removed": Kind(OTHERS, NAMED, False, "mappings"),
    "loinc_auto_undone": Kind(OTHERS, NAMED, False, "normalize"),
    "source_mapping_proposed": Kind(OTHERS, NAMED, False, "sources"),
    "source_mapping_answered": Kind(OTHERS, NAMED, False, "sources"),
    "lab_marks_seen": Kind(NO_WORDS, NAMED, False, "lab_marks"),
    "lab_marks_unseen": Kind(NO_WORDS, NAMED, False, "lab_marks"),
    "panel_accepted": Kind(OTHERS, NAMED, False, "panels"),
    "panel_withdrawn": Kind(NO_WORDS, NAMED, False, "panels"),
    "panel_declined": Kind(NO_WORDS, NAMED, False, "panels"),
    "set_range_accepted": Kind(OTHERS, RENAMED, True, "set_ranges"),
    "set_range_withdrawn": Kind(NO_WORDS, RENAMED, True, "set_ranges"),
    "set_range_printed_kept": Kind(NO_WORDS, RENAMED, True, "set_ranges"),
    "range_condition_set": Kind(NO_WORDS, RENAMED, True, "set_ranges"),  # its own name would date a pregnancy
    "range_condition_removed": Kind(NO_WORDS, RENAMED, True, "set_ranges"),
    "draw_fasting_set": Kind(NO_WORDS, RENAMED, True, "set_ranges"),
    # warnings
    "safety_rule_accepted": Kind(OTHERS, NAMED, True, "safety_rules"),
    "safety_rule_declined": Kind(NO_WORDS, NAMED, False, "safety_rules"),  # changes no banner and no signal
    "safety_rule_withdrawn": Kind(NO_WORDS, NAMED, True, "safety_rules"),
    # home readings, diaries, wearables and the phone
    "vital_logged": Kind(TYPED, HIDDEN, True, "home_readings"),  # agents read `home_readings` instead
    "vital_removed": Kind(NO_WORDS, HIDDEN, True, "home_readings"),
    "vital_restored": Kind(NO_WORDS, HIDDEN, True, "home_readings"),
    "diary_logged": Kind(TYPED, HIDDEN, False, "diaries"),  # agents never learn of a diary (owner, 26 Dec 2026), so no evidence is refused for one
    "diary_corrected": Kind(TYPED, HIDDEN, False, "diaries"),
    "diary_removed": Kind(NO_WORDS, HIDDEN, False, "diaries"),
    "diary_restored": Kind(NO_WORDS, HIDDEN, False, "diaries"),
    "diary_linked": Kind(NO_WORDS, HIDDEN, False, "diaries"),
    "diary_held": Kind(TYPED, HIDDEN, False, "diaries"),
    "diary_dismissed": Kind(NO_WORDS, HIDDEN, False, "diaries"),
    "biometric_source_picked": Kind(NO_WORDS, NAMED, False, "biometrics"),
    "phone_note": Kind(TYPED, NAMED, False, "phone_queue"),
    "phone_note_dismissed": Kind(NO_WORDS, NAMED, False, "phone_queue"),
    "phone_unmatched": Kind(TYPED, NAMED, False, "phone_queue"),
    "phone_dismissed": Kind(TYPED, NAMED, False, "phone_queue"),
    "phone_alias_changed": Kind(TYPED, NAMED, False, "phone_queue"),
}

# Kinds that only the tests and the invented data write: older ones, or made up to try what an unknown one does.
MADE_UP = {None, "symptom", "note", "zz", "zz_other", "issue.reported", "reconciliation_undone", "a_kind_from_a_newer_version"}


def _texts(value):
    if isinstance(value, dict):
        value = list(value.values())
    if isinstance(value, list):
        for v in value:
            yield from _texts(v)
    elif isinstance(value, str):
        yield value


def why_not(event: dict) -> str:
    """"" when an entry is as `KINDS` says, else what is wrong. More than one word is taken for text."""
    kind = event.get("kind")
    if kind in MADE_UP:
        return ""
    if kind not in KINDS:
        return f"{kind!r} isn't in tests/event_kinds.py: add it (docs/architecture/checklists.md, An event kind)"
    fields = {k: v for k, v in event.items() if k not in ("ts", "date")}
    if KINDS[kind].words == NO_WORDS and any(re.search(r"[^\W\d_]", t) and " " in t.strip() for t in _texts(fields)):
        return f"{kind!r} holds words, and tests/event_kinds.py says it holds none"
    return ""
