"""Synthetic tracking for `serve --fixtures`: an issue with check-ins, some history answers and an agent's open
clarifying questions, medications, home readings typed on the page, a phone quick note waiting for each person, Garmin weeks, a mapped wearable's daily readings and an imaging study. The
spouse's issue has no body system, as an issue reported before body systems existed.

Every value is invented, and the dates are fixed, so the demo is the same on every run. `demo_fixtures` writes
it before the cache is built; tests use it for the timeline charts.
"""

from __future__ import annotations

import json
from datetime import date, datetime, timedelta, timezone

from diagnoser import diaries, events, garmin, history_form, home_readings, issues, phone, regimen, rxnorm, wearables

ISSUE, SPOUSE_ISSUE = "is-00000000000000a1", "is-00000000000000b1"
ASK = "ask-00000000000000c1"
ANSWERS = {"side": "left", "start": "gradually, over weeks or longer", "night": "no", "msk_startup": "yes", "msk_load": "yes"}
ASKED = [
    {"question": "Is it worst in the middle of the zindle, or where it meets the bone?", "choices": ["in the middle", "where it meets the bone", "both"],
     "why": "tells apart trouble along the tendon from trouble where it attaches", "term": "mid-portion or insertional"},
    {"question": "Does squeezing the zindle from both sides hurt?", "why": "a tender spot on squeezing points to the tendon itself"},
]
IMAGING_DOC = "d000000000000009"
ITEM, ITEM_LONG = "it-00000000000000e1", "it-00000000000000e2"
FIRST_MONDAY = date(2026, 8, 3)
WEEKS = 16
BAND = "demo-band"  # a mapped wearable, as `diagnoser import` leaves one
NOTES = {"pa": "Zindle 5/10 after stairs, took ibuprofen", "pb": "Shoulder not 5/10 any more, maybe 2 or 3"}  # the second leaves its score empty
# Home readings as the Trends form saves them: (sign, values, unit, when, more).
READINGS = [
    ("blood-pressure", ["118", "76"], "mmHg", "2026-11-02T07:30", {"site": "Left arm", "position": "Seated", "device": "Synthetic arm cuff"}),
    ("blood-pressure", ["124", "79"], "mmHg", "2026-11-02T20:10", {"site": "Left arm", "position": "Seated", "device": "Synthetic arm cuff"}),
    ("blood-pressure", ["121", "77"], "mmHg", "2026-11-09T07:25", {"site": "Left arm", "position": "Seated", "device": "Synthetic arm cuff"}),
    ("blood-pressure", ["126", "81"], "mmHg", "2026-11-09T07:32", {"site": "Right arm", "position": "Standing", "device": "Synthetic arm cuff"}),
    ("weight", ["171.2"], "lb", "2026-11-02T07:20", {}),
    ("weight", ["77.4"], "kg", "2026-11-16T07:15", {}),
]
# Diary entries as the Diaries form saves them: (diary, form). A blank day stays blank, and one day is said to have none.
DIARY_ENTRIES = [
    ("bowel", {"at_date": ["2026-11-09"], "at_time": ["07:40"], "f:type": ["3"]}),
    ("bowel", {"at_date": ["2026-11-10"], "at_time": ["08:05"], "f:type": ["4"]}),
    ("bowel", {"at_date": ["2026-11-10"], "at_time": ["18:20"], "f:type": ["5"], "f:signs": ["urgent"], "f:notes": ["After the synthetic picnic"]}),
    ("bowel", {"none": ["1"], "at_date": ["2026-11-11"]}),
    ("bowel", {"at_date": ["2026-11-13"], "at_time": ["07:15"], "f:type": ["2"], "f:signs": ["straining"]}),
    ("bowel", {"at_date": ["2026-11-14"], "f:type": ["4"]}),
    ("headache", {"at_date": ["2026-11-05"], "at_time": ["14:00"], "until_date": ["2026-11-05"], "until_time": ["18:30"], "f:worst": ["6"], "f:where": ["left"],
                  "f:signs": ["nausea", "light"], "f:taken": ["Synthetic tablet"], "f:helped": ["some"], "f:before": ["Slept badly"]}),
    ("headache", {"at_date": ["2026-11-14"], "at_time": ["21:00"], "until_date": ["2026-11-15"], "until_time": ["06:00"], "f:worst": ["4"], "f:where": ["front"]}),
]
_SEVERITY = [6, 5, 5, None, 4, 3, 4, 2, 3, 2]


def _events() -> list[tuple[str, dict]]:
    out = [
        ("pa", events.new(issues.REPORTED, "2026-08-10T16:00:00Z", issue_id=ISSUE, issue="Left zindle pain", body_site="left zindle", onset="2026-08",
                          body_system="msk")),
        ("pa", events.new(issues.ANSWERED, "2026-08-10T16:05:00Z", issue_id=ISSUE, answers={
            k: {"question": history_form.QUESTIONS[k].text, "answer": v, **({"detail": "more hill repeats"} if k == "msk_load" else {})}
            for k, v in ANSWERS.items()})),
        ("pa", events.new(issues.ASKED, "2026-11-20T10:00:00Z", ask_id=ASK, issue_id=ISSUE, by="agent", context_hash="0" * 64,
                          questions=history_form.check_asked(ASKED))),
        ("pb", events.new(issues.REPORTED, "2026-08-11T16:00:00Z", issue_id=SPOUSE_ISSUE, issue="Stiff shoulder", onset="2026")),
        ("pa", events.new(regimen.ADDED, "2026-08-12T09:00:00Z", item_id=ITEM, name="Ibuprofen", item_kind="otc", ingredients=["ibuprofen"])),
        ("pa", events.new(regimen.STARTED, "2026-08-12T09:01:00Z", item_id=ITEM, date="2026-08-12", precision="day", dose_amount=200, dose_unit="mg")),
        ("pa", events.new(regimen.STOPPED, "2026-09-20T09:00:00Z", item_id=ITEM, date="2026-09", precision="month")),
        ("pa", events.new(regimen.ADDED, "2026-08-12T09:02:00Z", item_id=ITEM_LONG, name="Vitamin D3", item_kind="supplement",
                          ingredients=["cholecalciferol"])),
        ("pa", events.new(regimen.STARTED, "2026-08-12T09:03:00Z", item_id=ITEM_LONG, date="2025", precision="year", dose_amount=1000, dose_unit="IU")),
    ]
    out += [("pa", events.new(home_readings.LOGGED, f"2026-11-17T18:00:0{n}Z", sign=sign, values=values, unit=unit, taken_at=at, **more))
            for n, (sign, values, unit, at, more) in enumerate(READINGS)]
    out += [(profile, events.new(phone.NOTE, "2026-11-23T01:30:00Z", via="phone", response_id=f"demo-note-{profile}", local_date="2026-11-22", note=note))
            for profile, note in NOTES.items()]
    for n, severity in enumerate(_SEVERITY):
        day = date(2026, 8, 12) + timedelta(days=11 * n)
        out.append(("pa", events.new(issues.CHECKIN, f"{day}T18:30:00Z", issue_id=ISSUE, severity=severity, stiffness=30 - 2 * n)))
    return out


def garmin_extract() -> dict:
    """`garmin.json` as an import leaves it: 16 weeks of runs and rides (one week off), HRV and load by day."""
    acts, daily = [], []
    for w in range(WEEKS):
        monday = FIRST_MONDAY + timedelta(weeks=w)
        if w != 6:  # a week off: no activity, no bar
            for offset, kind, minutes, km, load in ((1, "running", 40 + w, 7 + w / 4, 70 + 3 * w), (5, "cycling", 75, 30 + w, 60)):
                day = monday + timedelta(days=offset)
                acts.append({"key": f"{w:016x}{offset:016x}", "type": kind, "start_utc": f"{day}T14:00:00Z", "start_local": f"{day}T09:00:00",
                             "duration_s": minutes * 60.0, "moving_s": minutes * 60.0 - 30, "distance_m": km * 1000.0, "training_load": float(load)})
        for d in range(7):
            day = (monday + timedelta(days=d)).isoformat()
            daily += [{"date": day, "metric": "hrv_overnight", "value": 44.0 + (w * 7 + d) % 9, "unit": "ms"},
                      {"date": day, "metric": "training_load_acute", "value": 300.0 + 8 * w + d, "unit": None},
                      {"date": day, "metric": "training_load_chronic", "value": 310.0 + 5 * w, "unit": None},
                      {"date": day, "metric": "acwr", "value": 1.0, "unit": None}]
    return {"version": garmin.EXTRACT_VERSION, "parser": garmin.PARSER, "activities": acts, "daily": daily}


def band_extract() -> dict:
    """`daily.json` of a mapped wearable: resting heart rate, sleep and steps over the Garmin weeks, a few days missing."""
    rows = []
    for n in range(WEEKS * 7):
        if n % 17 == 5:  # a day the band wasn't worn: no reading, so the line breaks
            continue
        day = (FIRST_MONDAY + timedelta(days=n)).isoformat()
        rows += [{"date": day, "metric": "resting_hr", "value": 58.0 + n % 5 - n // 28, "unit": "bpm"},
                 {"date": day, "metric": "sleep_min", "value": 400.0 + (n * 37) % 90, "unit": "min"},
                 {"date": day, "metric": "steps", "value": 6000.0 + (n * 911) % 5000, "unit": "count"}]
    return {"version": wearables.EXTRACT_VERSION, "source": BAND, "table": "daily", "mapping_hash": "0" * 64, "rows": rows}


def write_demo_tracking(fx) -> None:
    for profile, ev in _events():
        events.append(fx.data_root, profile, "desktop", ev)
    for n, (key, form) in enumerate(DIARY_ENTRIES):
        fields = diaries.entry_fields(fx.data_root, diaries.by_key(key), form, datetime(2026, 11, 20, 12, tzinfo=timezone.utc))
        events.append(fx.data_root, "pa", "desktop", events.new(diaries.LOGGED, f"2026-11-17T19:00:{n:02d}Z", **fields))
    rxnorm.store(fx.data_root, "ibuprofen", [{"rxcui": "5640", "name": "ibuprofen"}], "2026-11-20")  # as `import --refs` leaves it
    folder = fx.data_root / "imports" / "pa" / garmin.SOURCE / "2026-11-23-00000000"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / garmin.EXTRACT).write_text(json.dumps(garmin_extract(), indent=1) + "\n", encoding="utf-8")
    (folder / garmin.ORDER).write_text("1\n", encoding="utf-8")
    band = fx.data_root / "imports" / "pa" / BAND / "2026-11-23-00000001"
    band.mkdir(parents=True, exist_ok=True)
    (band / wearables.EXTRACT).write_text(json.dumps(band_extract(), indent=1) + "\n", encoding="utf-8")
    (band / wearables.ORDER).write_text("1\n", encoding="utf-8")
    doc = {
        "doc_id": IMAGING_DOC, "source_kind": "digital", "doc_type": "imaging_report", "doc_date": "2026-09-02", "pages": 1,
        "revision": 1, "machine": "desktop", "verified_at": "2026-09-03T12:00:00Z",
        "imaging_studies": [{"page": 1, "modality": "XR", "region": "left zindle", "impression": "No fracture.", "incidental": 0}],
        "lab_results": [{"page": 1, "collected_at": "2026-09-02", "analyte_raw": a, "value_raw": v, "value_num": float(v), "unit_raw": u}
                        for a, v, u in (("Hemoglobin A1c", "5.4", "%"), ("TSH", "2.0", "mIU/L"))],
    }
    verified = fx.data_root / "verified" / "pa"
    verified.mkdir(parents=True, exist_ok=True)
    (verified / f"{IMAGING_DOC}.json").write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8")
