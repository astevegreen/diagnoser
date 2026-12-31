"""The local page (PLAN §4.5). In M0 it holds the settings gate and this machine's status.

Protections, all checked on every request:
- `Host` must be `127.0.0.1:<port>`; writes must also carry `Origin: http://127.0.0.1:<port>`
  (only `POST /_reopen`, which a second launch calls from Python, may omit it);
- with real data, every request needs the session cookie. The browser gets it once, by
  trading a one-time token (60 s, single use, never printed or written to disk) at `/_auth`;
- strict headers: a CSP with no scripts at all, no framing, no caching, and a referrer
  policy that keeps the token out of any `Referer`.

The words typed in the search box stay out of addresses and logs (search.py).

A request that fails shows one fixed text, with the same headers; its traceback goes to `.local/logs/`
and nothing to the console, because it can hold a path or a file name.

Owner-only actions live here, never in the CLI:
- confirming the agent data settings (the settings gate), and revoking that confirmation;
- M1.0: assigning a profile to each document in a raw root that mixes people;
- M1: reviewing and verifying staged documents (review.py), one per screen;
- M1: the spot check of FHIR imports (spotcheck.py);
- M1: reading results out of a document kept as a local note (results.py);
- M1: dropping or restoring one row of a verified document (rowdrop.py);
- M1: the de-dup override, on the Duplicates page (dedup.py);
- M1: closing or dismissing a follow-up on the trends page (followups.py);
- marking a report the records mention but don't hold, and drafting a request for it (missing_records.py);
- M1: confirming, changing, taking out or rejecting LOINC map entries, and saving the suggested codes together (mappings.py).
- M2a: the medication log: adding, starting, changing a dose, stopping, and confirming the current list (medications.py),
  and answering the reconciliation queue (reconcile.py), confirming an agent's proposal among them;
  mapping or dismissing the phone entries whose item name matched nothing, adding items for them, and saving,
  changing and removing aliases, and logging or dismissing quick notes (phone_queue.py).
- M2b: issues: reporting, editing, closing and reopening an issue, logging a check-in, and acknowledging a
  red-flag banner (issues.py, redflags.py); which labs an issue's differential sees (every test or the ones the
  owner ticks, and how many of each test's newest results).
- M3: possibilities: a hypothesis's status, ruling something out with a reason, and withdrawing that (possibilities.py).

The inventory screen shows file names, because this page is the one place
real names may appear (PLAN §4.2).
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import re
import secrets
import sqlite3
import threading
import time
import tomllib
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from functools import lru_cache
from pathlib import Path
from typing import TYPE_CHECKING, Callable
from urllib.parse import parse_qs, urlsplit

if TYPE_CHECKING:
    from diagnoser.serve.tasks import TaskState

from fastapi import FastAPI, Form, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import HTMLResponse, PlainTextResponse, RedirectResponse, Response
from jinja2 import Environment, FileSystemLoader, select_autoescape
from markupsafe import Markup

from diagnoser import address, body_scans, cultures, docname, events, gates, home_readings, lab_marks, markdown_view, microbiome, paper_diagnoses, paper_medicines, score_charts, skin_tests, skipped, test_numbers, trust, verifylock, vital_signs
from diagnoser.config import ConfigError, Context, MachineConfig
from diagnoser.dates import day_words, is_iso_day, local_day
from diagnoser.errors import GateRefused, UserError, log_exception
from diagnoser.layout import DOC_ID, PROFILE, check_layout
from diagnoser.place import place
from diagnoser.serve import banner_links, page_words, paper_meds
from diagnoser.serve import chart_offer
from diagnoser.serve import lab_marks as marks_page
from diagnoser.serve import people as people_list
from diagnoser.serve import paper_diagnoses as dx_page
from diagnoser.serve import tour as _tour
from diagnoser.serve import upkeep
from diagnoser.serve.dashboard import backup_due

COOKIE = "diagnoser_session"
PROFILE_COOKIE = "diagnoser_profile"
THEME_COOKIE = "diagnoser_theme"  # "light" or "dark"; no cookie means follow Windows
TEXT_COOKIE = "diagnoser_text_size"  # "large" or "xlarge"; no cookie means Normal
THEMES = ("light", "dark")
TOKEN_TTL_SECONDS = 60
IDLE_MINUTES = 240

PROFILE_SCOPED_PATHS = frozenset({
    "/issues",
    "/medications",
    "/trends",
    "/trends/reports",
    "/diaries",
    "/duplicates",
    "/possibilities",
    "/briefs",
    "/card",
    "/garmin",
    "/genome",
    "/phone",
    "/lab-marks",
})

NAV_GROUPS = (
    ("Home", (("/", "Home"),)),
    # What the records say first; the work of getting records in second.
    ("Health", (("/issues", "Issues"), ("/medications", "Medications"), ("/trends", "Trends"), ("/diaries", "Diaries"), ("/briefs", "Briefs"), ("/possibilities", "Possibilities"), ("/garmin", "Garmin"), ("/genome", "Genome"))),
    ("Records", (("/review", "Review"), ("/spot-check", "Spot-check"), ("/duplicates", "Duplicates"), ("/inventory", "Inventory"))),
    ("Settings", (("/setup", "Setup"), ("/mappings", "LOINC map"), ("/ranges", "Set ranges"), ("/panels", "Panel names"), ("/safety", "Safety rules"), ("/sources", "Source map"), ("/phone", "Phone queue"), ("/sent", "What was sent"), ("/share-check", "Share check"))),
)
# The groups the sidebar links one by one. The pages of every other group are listed on Records & setup
# (upkeep.py), so a new upkeep page is one more link above.
SIDEBAR_GROUPS = ("Home", "Health")
# Health pages the sidebar shows only for a person who has that data; their addresses always work.
DATA_PAGES = ("/garmin", "/genome")

HERE = Path(__file__).parent
_env = Environment(loader=FileSystemLoader(HERE / "templates"), autoescape=select_autoescape(["html"]))
_env.filters["place"] = place  # a row's page or lines, one label on every screen
_env.filters["is_iso_day"] = is_iso_day
_env.filters["doc_label"] = docname.label  # a document by its type and date, never its id alone (docname.py)
_env.filters["local_day"] = local_day  # a ruling's UTC stamp, shown as the day it was here (as the brief and record-differential)
_env.filters["day_words"] = day_words  # a date for a person to read, with the month as a word
_env.filters["highlight_redacted"] = markdown_view.highlight_redacted_text
_env.filters["page_words"] = page_words.page_words  # a message as the page says it, with no command in it
_env.filters["linked"] = banner_links.linked  # a banner's text, with the pages it names as links
_env.filters["person"] = lambda token, nav: next((p["display_name"] for p in (nav or {}).get("profiles_meta", ()) if p["token"] == token), token)
_env.globals["backup_due"] = backup_due
_env.globals["scan_value"] = body_scans.shown
_env.globals["how_checked"] = lambda mark: "" if not mark else Markup(  # beside a value no person checked (`trust.mark`)
    ' <span class="muted">{}</span>' if mark == trust.MARKS[trust.IMPORTED] else ' <span class="badge info">{}</span>').format(mark)
_env.globals["address_code"] = address.code  # in a link, where a health word would stand
_env.globals["long_group"] = microbiome.LONG_GROUP  # a longer table on the microbiome page starts closed
_env.globals["tour"] = _tour.anchor  # a step's marker in a template (serve/tour.py)
_env.globals["tour_panel"] = _tour.current_panel
_env.globals["skin_heading"], _env.globals["skin_no_date"] = skin_tests.HEADING, skin_tests.NO_DATE  # the Briefs page and the card
_env.filters["tour_rich"] = _tour.rich

CSP = "default-src 'none'; style-src 'self'; img-src 'self'; form-action 'self'; frame-ancestors 'none'; base-uri 'none'"
SCRIPT_CSP = "default-src 'none'; script-src 'self'; connect-src 'self'; style-src 'self'; img-src 'self'; form-action 'self'; frame-ancestors 'none'; base-uri 'none'"

_LISTS_STAY = "A medicine or an issue that you entered from a paper stays on the first person's lists: if it isn't theirs, take it off there."
MESSAGES = {
    "confirmed": ("ok", "Confirmed. AI tools you use on this computer can now read your records through Diagnoser, with what is on your privacy lists hidden."),
    "agent_not_used": ("ok", "Saved: you don't use Claude or Antigravity on this computer. AI tools can't read your records through Diagnoser until you confirm the two settings."),
    "profile_saved": ("ok", "Saved."),
    "revoked": ("warn", "Confirmation removed. AI tools can't read your records through Diagnoser on this computer any more."),
    "both": ("warn", "Tick both boxes, after checking both settings, to confirm."),
    "noconfig": ("warn", "This computer isn't set up yet. Ask the person who set this up to finish it."),
    "reextracted": ("ok", "Re-extracted under the current mapping; check the rows below."),
    "assigned": ("ok", "Saved. Your answers are kept when Diagnoser looks in your folders again."),
    "papers_moved": ("ok", "Saved. A paper that was read already has left the lists, charts and briefs it was in, and waits on Review to be checked under the other person. " + _LISTS_STAY + " To undo the move, pick the first person here again. Until the other person has checked the paper, it goes back as it was; after that, it waits to be checked again."),
    "papers_back": ("ok", "Saved. The papers are back with the person who had them before, as they were."),
    "papers_mixed": ("ok", "Saved. A paper that came from the person you picked is back with them as it was. Any other that was read already waits on Review to be checked under them. " + _LISTS_STAY),
    "papers_partly": ("warn", "Some papers were moved, but not all. One that came with a health-record file, has results waiting to be checked, or is in the other person's records already stays where it is, and so does one whose file couldn't be written just now. Look at the list below. A paper that was moved after it was read waits on Review to be checked under the other person. " + _LISTS_STAY),
    "papers_stay": ("warn", "No paper could be moved. One that came with a health-record file, has results waiting to be checked, or is in the other person's records already stays where it is, and so does one whose file couldn't be written just now. Open it on Review to see why, or try again."),
    "papers_unpicked": ("warn", "Nothing changed: tick the papers first, then pick whose they are."),
    "papers_failed": ("fail", "A file couldn't be written, so not every paper was moved. Look at the list below, then try again."),
    "folder_saved": ("ok", "Saved. Papers in that folder now belong to who you said."),
    "folder_unpicked": ("warn", "Nothing was saved: tick whose papers are in that folder."),
    "folder_failed": ("fail", "Whose papers are in that folder couldn't be saved. Try again, or add the person on Setup and pick the folder there."),
    "pictures_saved": ("ok", "Saved. Pictures you marked as documents can be read now. Your answers are kept when Diagnoser looks in your folders again."),
    "authors_saved": ("ok", "Saved who wrote those files. Files written by you or an AI chat are listed below to check before anything is sent."),
    "authors_failed": ("fail", "Not everything could be saved. Look at the papers below, then try again."),
    "paper_kept": ("ok", "Saved. What you chose to keep stays on this computer and isn't sent. The next time you read papers, its text is kept here as a note. Its results aren't read out into your lists and charts."),
    "authors_kept": ("ok", "Saved who wrote those files. What you chose to keep stays on this computer and isn't sent. Files written by you or an AI chat are listed below to check before anything is sent."),
    "paper_not_kept": ("ok", "Saved. That paper isn't kept back any more. It is sent the next time you read papers, once you have said who wrote it. One that you or an AI chat wrote waits until you have checked what would be sent."),
    "keep_failed": ("fail", "Your choice couldn't be saved, so nothing changed. Try again."),
    "folder_authors_saved": ("ok", "Saved folder default authors. New files in those folders will use them; personal files still wait for your approval before sending."),
    "sending_send": ("ok", "Saved. That file is sent as you saw it, the next time you read papers."),
    "sending_note": ("ok", "Saved. That file stays on this computer: the next time you read papers, Diagnoser keeps it as a local note."),
    "sending_leave": ("ok", "Saved. That file is left out, and nothing reads it."),
    "unchanged": ("warn", "Nothing changed."),
    "draft": ("ok", "Draft saved. It opens here next time, on either machine."),
    "order_applied": ("ok", "The dates below are read the way you said. Dates you typed yourself stay as they are; check them, then press Verify."),
    "order_auto_read": ("ok", "Saved. Its dates were all that report waited for, so it was read automatically with the dates the way you said. Here is what is left."),
    "order_auto_read_part": ("ok", "Saved. The dates are read the way you said, and the rows that passed every check were read automatically. Check the rest below, then press Verify."),
    "date_applied": ("ok", "Collection date applied to the document and its rows; check them below, then press Verify."),
    "line_added": ("ok", "The line is filled in as an added row below. Check it against the page, its date too, then press Verify."),
    "verified": ("ok", "Verified and saved. Here is the next one."),
    "dismissed": ("ok", "Dismissed from the review queue. The original file was left untouched."),
    "reading_set_aside": ("ok", "The reading is set aside: the note is as it was. Reading it again is free."),
    "not_mine": ("ok", "Taken out of these records, with everything read from it. The original file is untouched. A medicine or an issue that you entered from it yourself stays on their lists."),
    "deleted_for_good": ("ok", "Deleted for good: what was read from the paper, and every copy Diagnoser kept of it. The original file is untouched, and Diagnoser won't offer it again."),
    "filed_under": ("ok", "Taken out of these records and filed under the other person, where it waits on Review to be checked. " + _LISTS_STAY + " To undo that later, open the paper under the other person and choose This paper isn't mine."),
    "put_back": ("ok", "Put back: the paper, and everything read from it, is in these records again."),
    "restored": ("ok", "Restored: the document is back in the review queue, with any draft you had."),
    "checkin_removed": ("ok", "Check-in removed. Its entry stays in the saved entries, marked removed."),
    "checkin_restored": ("ok", "Check-in brought back."),
    "dedup": ("ok", "Saved. Press Update database on Setup to apply it; this page shows the records database as of the last update."),
    "fu_closed": ("ok", "Saved. The follow-up left the open list; Update database on Setup records it in the records database."),
    "reading_saved": ("ok", "Reading saved. It is on its chart and in the list of readings you typed."),
    "reading_removed": ("ok", "Reading removed. Its entry stays in the saved entries, marked removed."),
    "reading_restored": ("ok", "Reading brought back."),
    "diary_saved": ("ok", "Entry saved. It is in the list below."),
    "diary_corrected": ("ok", "Entry corrected. The earlier version stays in the saved entries, marked corrected."),
    "diary_removed": ("ok", "Entry removed. It stays in the saved entries, marked removed."),
    "diary_restored": ("ok", "Entry brought back."),
    "diary_dismissed": ("ok", "Dismissed. The phone's entry isn't in the diary; what was sent stays in the saved entries."),
    "diary_linked": ("ok", "Saved. This diary shows on that issue's timeline chart."),
    "diary_unlinked": ("ok", "Saved. This diary isn't kept with an issue now."),
    "missing_marked": ("ok", "Saved. Marked items are listed below the open ones, each with Undo."),
    "missing_open": ("ok", "Mark removed: the item is on the open list again."),
    "row_confirmed": ("ok", "Value confirmed. It now counts as confirmed on Trends, Briefs, and context."),
    "row_rejected": ("warn", "Marked as wrong. Auto-read is suspended for this lab and model, and its unconfirmed rows returned to Review. You can allow the lab again on Setup under Auto-read."),
    "lab_allowed": ("ok", "Allowed again. Auto-read can use what this model reads from this lab. A document you marked a wrong value in still waits in Review until you check it."),
    "lab_still_stopped": ("warn", "Saved, but this lab and model are still stopped: another wrong value was marked since the page was loaded. It is listed below."),
    "lab_not_stopped": ("warn", "Nothing changed: that lab and model weren't stopped any more, or the page was out of date. The list below is up to date."),
    "auto_read_on": ("ok", "Auto-read for digital lab PDFs is on. Unconfirmed rows from qualified models and reviewed labs are now applied."),
    "auto_read_no_model": ("warn", "Auto-read is on, but no reading model has passed the test set yet, so nothing is read automatically: every result still waits in Review."),
    "auto_read_second_untested": ("warn", "Saved. Auto-read is on, but nothing is sent to the second model yet: both models have to pass the reading test below first."),
    "auto_read_off": ("ok", "Auto-read for digital lab PDFs is off. All unconfirmed auto-read rows have returned to Review without moving any files."),
    "brief_questions_saved": ("ok", "Questions for the doctor saved. They will appear on the brief."),
    "brief_earlier_answered": ("ok", "Saved. The questions you kept are on today's brief; the ones you removed won't be printed."),
    "allergies_none": ("ok", "Saved: no known allergies. The brief prints it as your own answer, with the date. To take it back, press Undo under Allergies."),
    "allergies_none_undone": ("ok", "Undone. The brief no longer says that you have no known allergies."),
    "allergy_added": ("ok", "Allergy added. It prints on the brief."),
    "allergy_removed": ("ok", "Allergy taken off the list. Put back, under Allergies, returns it."),
    "allergy_restored": ("ok", "Allergy put back on the list."),
    "allergy_import_settled": ("ok", "Saved. The brief prints what you chose; one you saved before keeps what it printed, so save a new one. To take it back, press Undo under Allergies."),
    "allergy_import_undone": ("ok", "Undone. That allergy waits for you again, under Allergies."),
    "skin_test_added": ("ok", "Added to your allergy list. The brief prints it with your allergies, not with the skin tests. To take it back, press Undo under Allergies."),
    "skin_test_kept": ("ok", "Saved: kept as a test result only. Nothing was added to your allergy list, and the brief still lists it with the positive skin tests. To take it back, press Undo under Allergies."),
    "skin_test_unsure": ("ok", "Saved: not sure yet. Nothing was added to your allergy list. You are asked again under Allergies."),
    "skin_test_undone": ("ok", "Undone. That skin test waits for your answer again, under Allergies."),
    "brief_draft_set_aside": ("ok", "Those drafted questions won't be printed. Your own are unchanged, and a new draft would show here."),
    "mapped": ("ok", "The code is saved. Press Update database on Setup so that your results get it."),
    "mapped_warn": ("warn", "The code is saved, but some of the results are in a unit that Diagnoser can't convert for it. They stay "
                    "off the charts. The list below says which. Press Update database on Setup so that your results get their codes."),
    "mapped_all": ("ok", "The ticked codes are saved. You can change or take out each one under Codes you saved."),
    "charted_all": ("ok", "Saved. Each result of those tests that has a date and a unit Diagnoser knows is on a chart now. You can change this on the LOINC map page."),
    "charted_some": ("warn", "Saved, except for suggestions that had changed since the page was loaded. Look at the ones below again."),
    "charted_rest": ("warn", "Saved, except for suggestions that had changed since the page was loaded. Trends still asks about those."),
    "mapped_some": ("warn", "Saved, except for suggestions that had changed since the page was loaded. Look at the ones below again."),
    "unmapped": ("ok", "The code is taken out. Press Update database on Setup to take the code off its results. If the test is one Diagnoser matches by itself, "
                 "that match comes back; press Not this test there to undo it."),
    "rejected": ("ok", "Turned down. No code was saved or changed."),
    "auto_undone": ("ok", "Automatic match undone. Press Update database on Setup to update charts, or enter a different code below."),
    "wearable_assigned": ("ok", "Saved. The next Import inbox & Garmin on Setup imports the file with the mapping you picked."),
    "wearable_cleared": ("ok", "Pick cleared. The file stays in inbox/ until you pick a mapping."),
    "wearable_unchanged": ("warn", "Nothing changed."),
    "source_confirmed": ("ok", "Source mapping saved. Press Import inbox & Garmin on Setup for wearable files in inbox/, or Read new papers on Setup for lab tables in a records folder."),
    "source_picked": ("ok", "Preferred source saved."),
    "source_rejected": ("ok", "Source mapping proposal rejected."),
    "tour_opening": ("ok", "The tour opens in a window of its own in a few seconds, on made-up records. This window stays on yours."),
    "tour_failed": ("fail", "The tour window couldn't be started. Try once more, or ask the person who set this up."),
    "med_added": ("ok", "Added to the log."),
    "med_added_name": ("ok", "Added to the log. Is its name right? The question is at the top of the page."),
    "med_name_kept": ("ok", "Noted: the name is right. It won't be asked about again."),
    "med_started": ("ok", "Started. It is on the current list."),
    "med_start_corrected": ("ok", "Start date corrected."),
    "med_start_corrected_planned": ("ok", "Start date saved. The page still shows a planned first day, because an item with planned dates counts only inside them. If that day is wrong, change its planned dates."),
    "med_start_corrected_past": ("ok", "Start date saved. The history still shows a planned first day, because an item with planned dates counts only inside them."),
    "med_changed": ("ok", "New dose saved; the history keeps the old one."),
    "med_stop_undone": ("ok", "Undone: it is on the current list again, as if it had never been stopped."),
    "med_entry_undone": ("ok", "Taken back. The history, the brief and what an AI helper sees now read as if it had never been entered."),
    "med_stopped": ("ok", "Stopped. It left the current list and stays in the history."),
    "med_confirmed": ("ok", "Current list confirmed for today."),
    "auto_lookup_on": ("ok", "Automatic medication name lookup is on. After you save a medication, the names still waiting for everyone here are looked up in the background. Only medicine and ingredient names go to RxNav, openFDA and NIH's DSLD, with no person named."),
    "auto_lookup_off": ("ok", "Automatic medication name lookup is off. Names are only looked up when you press Look up medication names on Setup."),
    "med_planned": ("ok", "Planned dates saved. The item counts as current only inside them."),
    "med_plan_cleared": ("ok", "Planned dates taken away. The item counts as current until it is stopped."),
    "med_renamed": ("ok", "Name saved. Its history, dates and links stay with it."),
    "med_name_fixed": ("ok", "Name put right. The earlier name no longer counts for warnings, marks or lookups; its history keeps both names."),
    "med_name_fix_undone": ("ok", "Correction taken back. The entry has its earlier name again, and that name counts as before."),
    "rec_dismissed": ("ok", "Dismissed, with your reason kept."),
    "rec_confirmed": ("ok", "Confirmed: it is on the log, marked as taken from your records, and the suggestion is answered."),
    "units_iu_named": ("ok", "Saved: units and IU now count as the same for that ingredient, so its doses that differed only by them match."),
    "units_iu_undone": ("ok", "Undone: units and IU count as different again for that ingredient; its dose questions come back after Update database on Setup."),
    "issue_created": ("ok", "Issue added to the list."),
    "issue_created_closed": ("ok", "Issue added as a closed one, under Closed issues below. An AI tool working on another issue sees it with its dates."),
    "symptom_attached": ("ok", "The document's symptom is now part of that issue."),
    "symptom_detached": ("ok", "Taken out of that issue. Open the document's symptom again to start an issue from it, or to add it to another one."),
    "issue_updated": ("ok", "Issue saved; its timeline keeps the change."),
    "issue_closed": ("ok", "Issue closed. It stays below, and can be reopened."),
    "issue_reopened": ("ok", "Issue reopened."),
    "checkin_logged": ("ok", "Check-in saved."),
    "note_issue_started": ("ok", "Saved: a new issue, with your note as its first check-in. See it, or add to it, on the Issues page."),
    "checkin_attached": ("ok", "Check-in attached to the issue."),
    "answers_saved": ("ok", "Answers saved. The next differential on this issue reads them."),
    "ask_dismissed": ("ok", "Set aside: the differential won't ask those questions again."),
    "labs_chosen": ("ok", "Saved. The next differential on this issue sees the labs you chose, and is told what you chose."),
    "papers_added": ("ok", "Paper saved: a differential on this issue may cite it."),
    "paper_removed": ("ok", "Paper taken off the list; runs already recorded keep it."),
    "flag_acknowledged": ("ok", "Acknowledged."),
    "reopened": ("ok", "Reopened for a correction: the verified values are in the fields. Verify saves the next revision."),
    "revised": ("ok", "Saved as a new revision; the earlier one is kept."),
    "noreopen": ("warn", "That document couldn't be reopened: it isn't verified in this profile, or its files couldn't be written."),
    "row_dropped": ("ok", "Row dropped; Restore brings it back. It takes effect at the next Update database on Setup."),
    "row_restored": ("ok", "Row restored. It takes effect at the next Update database on Setup."),
    "phone_mapped": ("ok", "Saved. What the phone sent under that name is with the medicine you picked, and the name means that medicine from now on. A list with another name still waiting stays below."),
    "phone_mapped_once": ("ok", "Saved with the medicine you picked. A medicine on your list has that name itself, so what the phone sends next under it goes to that one."),
    "phone_added": ("ok", "Added to your medicines, with what the phone sent about it. From now on the phone can use that name."),
    "phone_done": ("ok", "Removed from this page. That changed nothing on your medication list."),
    "phone_alias_changed": ("ok", "Changed: what the phone sends next under that name goes to the medicine you picked. What is already saved stays as it is."),
    "phone_alias_removed": ("ok", "Removed: what the phone sends next under that name goes to a medicine with the same name, or waits here."),
    "phone_note_logged": ("ok", "Logged as a check-in. It's on the Issues page, where you can remove it."),
    "phone_note_dismissed": ("ok", "That note is set aside for good; nothing went on the log."),
    "phone_dismissed": ("ok", "Dismissed. What the phone sent under that name is set aside, and nothing on your medication list changed."),
    "identities_saved": ("ok", "Privacy list saved."),
    "masked_saved": ("ok", "Added to the privacy list."),
    "setup_profile_saved": ("ok", "Saved."),
    "setup_profile_saved_ranges": ("ok", "Saved. My set range uses the new birth date or sex from the next Update database."),
    "profile_added": ("ok", "New person added. Next, fill in their privacy list below, so their names and details are removed from extracted records, text files and what AI tools read. Scans, photos and clinic PDFs sent to Google's Gemini reader still go as they are."),
    "gemini_key_saved": ("ok", "AI reader key saved in your Windows password vault."),
    "gemini_key_demo": ("ok", "AI reader key saved for this demo session only. Your real Windows password vault was not touched."),
    "excludes_saved": ("ok", "Folder and pattern exclusions saved."),
    "missing_forgotten": ("ok", "Removed those missing file entries from the inventory."),
}
MESSAGES |= paper_medicines.MESSAGES | paper_diagnoses.MESSAGES | lab_marks.MESSAGES
# A medication save that raises a red flag says so after its own message (`medications.FLAGGED`).
MESSAGES |= {
    f"{k}_flag": ("warn", f"{MESSAGES[k][1]} A safety rule you accepted now raises a red flag: read it on the Issues page.")
    for k in ("med_added", "med_added_name", "med_started", "med_start_corrected", "med_start_corrected_planned", "med_start_corrected_past", "med_planned", "med_plan_cleared",
              "med_renamed", "med_name_fixed", "med_name_fix_undone", "med_stop_undone", "med_entry_undone", "rec_confirmed", "paper_added",
              "phone_mapped", "phone_mapped_once", "phone_added")
}
_DOC_FIELD = re.compile(rf"doc-({DOC_ID})")
_PICTURE_FIELD = re.compile(rf"pic-({DOC_ID})")
_REVIEW_DOC = re.compile(rf"({PROFILE})/({DOC_ID})")
_PROFILE_RE = re.compile(PROFILE)
_EVENT_ID_RE = re.compile(r"ev-[0-9a-f]{8,32}")
_SCRIPT_PAGE_PATH = re.compile(rf"/(?:medications|issues)(?:/{PROFILE})?|/card|/setup(?:/run/extract|/tasks/[0-9a-f]{{16}})?")
# A lab row is six fields and an inventory row one, so a long report passes Starlette's own limit of 1000.
MAX_FIELDS = 20_000


def _has_checkin(root: Path, profile: str, checkin_id: str) -> bool:
    """Whether the check-in is on this person's log now: an old address, or another person's, says nothing was saved."""
    from diagnoser import issues

    if not profile or not _EVENT_ID_RE.fullmatch(checkin_id):
        return False
    try:
        return issues.load(root, profile).find_checkin(profile, checkin_id) is not None
    except (UserError, OSError):
        return False


@lru_cache(maxsize=1)
def _enhance_integrity() -> str:
    body = (HERE / "static" / "enhance.js").read_bytes()
    return f"sha256-{base64.b64encode(hashlib.sha256(body).digest()).decode('ascii')}"


def _same(ours: str, theirs: str) -> bool:
    """Compared as bytes: `compare_digest` refuses a text that isn't ASCII, which a request can send."""
    return hmac.compare_digest(ours.encode("utf-8"), theirs.encode("utf-8", "replace"))


@dataclass
class ServeState:
    ctx: Context
    port: int
    mode: str = "real"  # "real" or "fixtures"
    opener: Callable[[str], None] | None = None
    idle_seconds: float = IDLE_MINUTES * 60
    clock: Callable[[], float] = time.monotonic
    shutdown: Callable[[], None] | None = None
    tokens: dict[str, float] = field(default_factory=dict)
    sessions: set[str] = field(default_factory=set)
    demo_gemini_key_set: bool = False
    # The guided tour (serve/tour.py), on the demo only: where it is, and the demo copy the launcher made.
    tour: _tour.TourRun | None = None
    tour_finished: bool = False
    demo_base: Path | None = None
    launch_tour: Callable[[], None] | None = None  # the real page's Take the tour: starts the demo window
    setup_notice: tuple[str, str] | None = None
    home_notice: tuple[str, str, str] | None = None  # level, text, and the card it is said on (its id; "" is the top of the page)
    rebuild_notice: tuple[str, str] | None = None
    # What waits on the upkeep pages, kept for the sidebar (upkeep.py): (key, when, statuses).
    upkeep_reading: tuple | None = None
    upkeep_generation: int = 0
    last_activity: float = 0.0
    again_round: str = field(default_factory=lambda: secrets.token_hex(8))  # setup_page.again_mark: new with each "Send again"
    tasks: dict[str, TaskState] = field(default_factory=dict)
    bg_refs_thread: threading.Thread | None = None
    _lock: threading.Lock = field(default_factory=threading.Lock)
    run_lock: threading.Lock = field(default_factory=threading.Lock)

    def __post_init__(self) -> None:
        self.last_activity = self.clock()

    @property
    def host(self) -> str:
        return f"127.0.0.1:{self.port}"

    @property
    def origin(self) -> str:
        return f"http://{self.host}"

    @property
    def needs_auth(self) -> bool:
        return self.mode == "real"

    # ---- one-time tokens and sessions -------------------------------------------
    def new_token(self) -> str:
        token = secrets.token_urlsafe(32)
        now = self.clock()
        with self._lock:
            self.tokens = {t: exp for t, exp in self.tokens.items() if exp > now}
            self.tokens[token] = now + TOKEN_TTL_SECONDS
        return token

    def take_token(self, token: str) -> bool:
        """True once, for a token issued less than 60 s ago."""
        if not token:
            return False
        with self._lock:
            match = next((t for t in self.tokens if _same(t, token)), None)
            if match is None:
                return False
            expires = self.tokens.pop(match)
        return self.clock() <= expires

    def new_session(self) -> str:
        sid = secrets.token_urlsafe(32)
        with self._lock:
            self.sessions.add(sid)
        return sid

    def valid_session(self, sid: str | None) -> bool:
        if not sid:
            return False
        with self._lock:
            return any(_same(s, sid) for s in self.sessions)

    def entry_url(self, path: str = "/") -> str:
        """The address a new window opens. Only the demo opens elsewhere than Home (the tour, `serve --tour`)."""
        if not self.needs_auth:
            return self.origin + path
        return f"{self.origin}/_auth?t={self.new_token()}"

    def open_window(self, path: str = "/") -> None:
        if self.opener is not None:
            self.opener(self.entry_url(path))

    def reopen_window(self, path: str = "/") -> None:
        """A second launch's window, opened in its own thread, where an error would print its traceback."""
        try:
            self.open_window(path)
        except Exception as exc:
            self.log(exc)

    def log(self, exc: Exception) -> None:
        """The full traceback goes to `.local/logs/`, never to the console. A log that can't be written is dropped."""
        try:
            log_exception(self.ctx.logs_dir, exc)
        except Exception:
            pass

    def set_setup_notice(self, level: str, text: str) -> None:
        with self._lock:
            self.setup_notice = (level, text)

    def pop_setup_notice(self) -> tuple[str, str] | None:
        with self._lock:
            notice, self.setup_notice = self.setup_notice, None
            return notice

    def set_home_notice(self, level: str, text: str, card: str = "") -> None:
        with self._lock:
            self.home_notice = (level, text, card)

    def pop_home_notice(self) -> tuple[str, str, str] | None:
        with self._lock:
            notice, self.home_notice = self.home_notice, None
            return notice

    def set_rebuild_notice(self, level: str, text: str) -> None:
        with self._lock:
            self.rebuild_notice = (level, text)

    def add_rebuild_notice(self, level: str, text: str) -> None:
        """As `set_rebuild_notice`, keeping what an earlier notice not yet shown said."""
        with self._lock:
            if self.rebuild_notice is not None:
                level = "warn" if "warn" in (level, self.rebuild_notice[0]) else level
                text = f"{self.rebuild_notice[1]} {text}"
            self.rebuild_notice = (level, text)

    def pop_rebuild_notice(self) -> tuple[str, str] | None:
        with self._lock:
            notice, self.rebuild_notice = self.rebuild_notice, None
            return notice

    def touch(self) -> None:
        self.last_activity = self.clock()

    def idle(self) -> bool:
        return self.clock() - self.last_activity > self.idle_seconds


_UNDOABLE = ("dismissed", "not_mine", "filed_under")


def _undo_doc(raw: str) -> str:
    """A `profile/doc_id` to offer Undo for, from the query string; anything else is dropped."""
    return raw if _REVIEW_DOC.fullmatch(raw or "") else ""


def _render(name: str, status: int = 200, *, headers: dict[str, str] | None = None, **ctx) -> HTMLResponse:
    """A page from its template. `theme` (base.html's colour scheme) comes from the shell's nav, or is given
    directly for a page without the shell (`_closed`). `text_size` comes the same way."""
    ctx.setdefault("nav", None)
    ctx.setdefault("theme", (ctx["nav"] or {}).get("theme", ""))
    ctx.setdefault("text_size", (ctx["nav"] or {}).get("text_size", ""))
    return HTMLResponse(_env.get_template(name).render(**ctx), status_code=status, headers=headers)


def _refilled(resp: HTMLResponse, root: Path, action: str, form: dict, fill: bool = True) -> HTMLResponse:
    """A refused save's page with the sent form still filled in (`refill`), unless what was typed holds an identifier: that is
    never shown again (`medications.shown_again`)."""
    from diagnoser import medications
    from diagnoser.serve import refill

    names = ("action", "item_id", "issue_id", "ask_id", "key", "mode", "symptom_doc", "symptom_key", "shown", "items", "tests")
    safe = medications.shown_again(root, {k: v for k, v in form.items() if k not in names})
    return refill.answer(resp, action, form if safe else {}, fill)


def _closed(request: Request | None, status: int, title: str, text: str) -> HTMLResponse:
    """A page without the shell (sign-in needed, an error, stopped), in the owner's Appearance and
    Text size picks."""
    return _render("closed.html", status, nav=None, theme=_theme(request), text_size=_text_size(request), title=title, text=text)


def _set_profile_cookie(response: Response, token: str) -> None:
    response.set_cookie(PROFILE_COOKIE, token, httponly=True, samesite="strict", path="/")


def _theme(request: Request | None) -> str:
    """The page's colour scheme: "light" or "dark" from the owner's pick, or "" to follow Windows."""
    value = request.cookies.get(THEME_COOKIE, "") if request is not None else ""
    return value if value in THEMES else ""


def _text_size(request: Request | None) -> str:
    """The page's text size: "large" or "xlarge" from the owner's pick, or "" for Normal."""
    from diagnoser import trends

    value = request.cookies.get(TEXT_COOKIE, "") if request is not None else ""
    return value if value in trends.TEXT_SCALES else ""


def _resolve_profile(request: Request | None, valid_tokens: list[str], explicit: str = "") -> str:
    if explicit and explicit in valid_tokens:
        return explicit
    if request is not None:
        cookie = request.cookies.get(PROFILE_COOKIE)
        if cookie and cookie in valid_tokens:
            return cookie
    return valid_tokens[0] if valid_tokens else ""


def _nav_item_active(req_path: str, item_path: str) -> bool:
    if item_path == "/":
        return req_path == "/"
    return req_path == item_path or req_path.startswith(item_path + "/")


_POST_ONLY_PREFIXES = (
    ("/briefs/", "/briefs"),
    ("/issues/", "/issues"),
    ("/medications/", "/medications"),
    ("/phone/", "/phone"),
    ("/lab-marks/", "/lab-marks"),
    ("/trends/", "/trends"),
    ("/duplicates/", "/duplicates"),
    ("/possibilities/", "/possibilities"),
    ("/spot-check/", "/spot-check"),
    ("/ranges/", "/ranges"),
    ("/panels/", "/panels"),
    ("/safety/", "/safety"),
    ("/settings/", "/"),
    ("/inventory/", "/inventory"),
    ("/profile/", "/"),
    ("/home/", "/"),
    ("/trust/", "/"),
)
_SETUP_POST_ONLY = frozenset({
    "/setup/identities",
    "/setup/profiles",
    "/setup/profiles/add",
    "/setup/gemini-key",
    "/setup/excludes",
    "/setup/auto-read",
    "/setup/auto-read/allow",
    "/setup/run/inventory",
    "/setup/run/import",
    "/setup/run/refs",
    "/setup/run/rebuild",
    "/setup/run/backup",
    "/setup/tasks/inventory",
    "/setup/tasks/extract",
    "/setup/tasks/import",
    "/setup/tasks/refs",
    "/setup/tasks/backup",
    "/setup/tasks/reading-test",
})


def _canonical_get_path(path: str) -> str:
    if path in _SETUP_POST_ONLY:
        return "/setup"
    if path.startswith("/setup/tasks/") and path.endswith("/cancel"):
        base = path[: -len("/cancel")]
        tid = base.rsplit("/", 1)[-1]
        return base if re.fullmatch(r"[0-9a-f]{16}", tid) else "/setup"
    if path.startswith("/review/") and (path.endswith("/dismiss") or path.endswith("/reopen") or path.endswith("/mask") or path.endswith("/set-aside") or path.endswith("/not-mine") or path.endswith("/delete")):
        return "/review"
    if path in PROFILE_SCOPED_PATHS:  # a page of its own under another one, as /trends/reports
        return path
    for prefix, target in _POST_ONLY_PREFIXES:
        if path.startswith(prefix):
            return target
    return path


def _safe_switch_target(raw_next: str, profile: str) -> str:
    if not raw_next or any(ord(c) < 32 or ord(c) == 127 for c in raw_next):
        return "/"
    if not raw_next.startswith("/") or raw_next.startswith("//") or raw_next.startswith("/\\"):
        return "/"
    parsed = urlsplit(raw_next)
    if parsed.scheme or parsed.netloc:
        return "/"
    path = parsed.path or "/"
    if not path.startswith("/") or path.startswith("//") or path.startswith("/\\"):
        return "/"
    path = _canonical_get_path(path)
    if path.startswith("/review/"):
        return "/review"
    if path.startswith("/briefs/"):
        return f"/briefs?profile={profile}"
    if path in PROFILE_SCOPED_PATHS:
        return f"{path}?profile={profile}{_kept_view(path, parse_qs(parsed.query).get('view', [''])[0])}"
    return path


def _kept_view(path: str, view: str) -> str:
    """The query part that keeps Trends in the set view across a switch of profile."""
    return "&view=set" if path == "/trends" and view == "set" else ""


def _pages_without_data(cache_db: Path, profile: str) -> set[str]:
    """The Garmin and Genome pages the sidebar leaves out: those the database holds nothing for, for this person.
    A database that can't be read hides neither, since it may hold the data."""
    from diagnoser import genome_reports

    tables = {
        "/garmin": ("garmin_weekly", "biometrics_daily"),  # the table: the unified view drops metrics with no picked source
        "/genome": ("pgx_phenotypes", "pgx_drug_links", *(r.table for r in genome_reports.REPORTS)),
    }
    try:
        if not cache_db.exists():
            return set(DATA_PAGES)
        conn = sqlite3.connect(f"file:{cache_db.as_posix()}?mode=ro", uri=True)
        try:
            held = {name for (name,) in conn.execute("SELECT name FROM sqlite_master WHERE type IN ('table', 'view')")}
            return {
                page for page, names in tables.items()
                if not any(conn.execute(f"SELECT 1 FROM {t} JOIN profiles p USING (profile_id) WHERE p.token = ? LIMIT 1",
                                        (profile,)).fetchone() for t in names if t in held)
            }
        finally:
            conn.close()
    except (sqlite3.Error, OSError):
        return set()


def build_nav_context(
    state: ServeState,
    request: Request | None,
    cfg: MachineConfig | None = None,
    active_profile: str = "",
) -> dict:
    try:
        if cfg is None:
            cfg = _load(state)
        profiles_list = _profiles(cfg.data_root) if cfg is not None and cfg.data_root else []
    except (ConfigError, OSError, tomllib.TOMLDecodeError, ValueError, AttributeError):
        profiles_list = []

    tokens = [t for t, _ in profiles_list]
    if active_profile and active_profile in tokens:
        resolved = active_profile
    else:
        resolved = _resolve_profile(request, tokens)

    profiles_meta = [
        {
            "token": tok,
            "display_name": name or tok,
            "slot": idx % 4,
            "active": tok == resolved,
        }
        for idx, (tok, name) in enumerate(profiles_list)
    ]
    active_obj = next((p for p in profiles_meta if p["active"]), None)
    req_path = request.url.path if request is not None else "/"
    nav_path = _canonical_get_path(req_path)
    if nav_path in PROFILE_SCOPED_PATHS and active_obj is not None:
        asked_view = request.query_params.get("view", "") if request is not None else ""
        current_path = f"{nav_path}?profile={active_obj['token']}{_kept_view(nav_path, asked_view)}"
    else:
        current_path = nav_path

    hidden = _pages_without_data(state.ctx.cache_db, active_obj["token"] if active_obj else "")
    nav_groups = []
    for group_label, items in NAV_GROUPS:
        if group_label not in SIDEBAR_GROUPS:
            continue
        group_items = []
        for path, label in items:
            if path in hidden:
                continue
            href = f"{path}?profile={active_obj['token']}" if (path in PROFILE_SCOPED_PATHS and active_obj is not None) else path
            group_items.append({
                "label": label,
                "href": href,
                "path": path,
                "current": "page" if _nav_item_active(req_path, path) else "",
            })
        nav_groups.append({"label": group_label, "items": group_items})

    # One link for every upkeep page: current on the list itself ("page") and on any page it lists ("true").
    on_upkeep_page = any(_nav_item_active(req_path, path) for path, _ in upkeep.listed())
    nav_groups.append({"label": "", "items": [{
        "label": upkeep.LABEL,
        "href": upkeep.PATH,
        "path": upkeep.PATH,
        "current": "page" if _nav_item_active(req_path, upkeep.PATH) else "true" if on_upkeep_page else "",
        **upkeep.summary(upkeep.reading(state, cfg)),
    }]})

    return {
        "current_path": current_path,
        "profiles_meta": profiles_meta,
        "people": people_list.state(cfg.data_root) if cfg is not None and cfg.data_root else "",
        "active_profile": active_obj,
        "nav_groups": nav_groups,
        "upkeep_back": on_upkeep_page,
        "theme": _theme(request),
        "text_size": _text_size(request),
        "version_notice": _version_notice(state),
        "skipped": skipped.notices(state.ctx.cache_db),
    }


def _version_notice(state: ServeState) -> str:
    """The banner when the cache was built by other code than this machine runs (one small read of its `meta` table)."""
    from diagnoser import rebuild, versioning

    return versioning.skew_notice(versioning.cache_skew(state.ctx.cache_db, rebuild.SCHEMA_VERSION))


def _profiles(root: Path | None) -> list[tuple[str, str]]:
    if root is None:
        return []
    path = root / "private" / "profiles.toml"
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
        return [(t, str(p.get("display_name", ""))) for t, p in sorted(data.get("profiles", {}).items())]
    except (OSError, ValueError, AttributeError):  # not TOML, not UTF-8 or the wrong shape: the front page says so (inventory_model)
        return []


def _logs_hint(state: ServeState) -> str:
    return f"the demo log folder ({state.ctx.logs_dir})" if state.mode == "fixtures" else ("." + "local/logs")


def _refresh_form(state: ServeState, cfg: MachineConfig) -> None:
    """Bring the phone Form's choices and reminder days up to date after a medication or phone-queue save. It never fails
    the save: the next import writes the same file."""
    from diagnoser import phone

    try:
        phone.refresh_choices(cfg.data_root)
    except Exception as exc:
        state.log(exc)


def _auto_rebuild(state: ServeState, cfg: MachineConfig) -> None:
    """Refresh health.sqlite after an owner save without ever failing or rolling back the save."""
    from diagnoser import rebuild, setup_page

    if not state.run_lock.acquire(blocking=False):
        state.set_rebuild_notice(
            "warn",
            "Saved, but the database refresh was skipped because another setup task is running. "
            "Click Update database on Setup when it finishes.",
        )
        return
    try:
        gates.check_encryption(state.ctx, cfg, what="Update database")
        rebuild.run_rebuild(state.ctx, cfg)
    except GateRefused as exc:
        state.set_rebuild_notice(
            "warn",
            f"Saved, but the database refresh was skipped ({setup_page.redact_message(state.ctx, cfg, str(exc))}).",
        )
    except UserError as exc:
        state.set_rebuild_notice(
            "warn",
            f"Saved, but the database refresh failed ({setup_page.redact_message(state.ctx, cfg, str(exc))}). "
            "Open Setup to check and retry.",
        )
    except (sqlite3.DatabaseError, OSError) as exc:
        state.log(exc)
        state.set_rebuild_notice(
            "warn",
            "Saved, but the local database couldn't be refreshed right now. "
            "Your change is safe; click Update database on Setup to retry.",
        )
    except Exception as exc:
        state.log(exc)
        state.set_rebuild_notice(
            "warn",
            "Saved, but the database refresh couldn't finish. "
            "Your change is safe; click Update database on Setup to retry.",
        )
    else:
        state.pop_rebuild_notice()  # the page's own message says it is saved; an earlier refresh that failed is made up for
    finally:
        state.run_lock.release()


def page_model(state: ServeState) -> dict:
    ctx = state.ctx
    try:
        cfg, cfg_error = ctx.load(), None
    except ConfigError as exc:
        cfg, cfg_error = None, str(exc)
    model: dict = {
        "mode": state.mode, "cfg": cfg, "cfg_error": cfg_error, "enc": None, "layout": None, "profiles": [], "inv": None,
        "review_waiting": 0, "setup": None,
    }
    if cfg is not None:
        model["enc"] = gates.encryption_status(ctx, cfg)
        if cfg.data_root:
            model["layout"] = check_layout(cfg.data_root)
            model["profiles"] = _profiles(cfg.data_root)
            model["inv"] = inventory_model(cfg, listings=False)
            from diagnoser import review, setup_page

            try:
                model["review_waiting"] = len(review.queue(cfg.data_root, auto_read=bool(cfg.auto_read_digital_labs)))
                model["setup"] = setup_page.build_checklist(state, cfg)
            except (UserError, OSError):
                pass  # Home's first block (loose_ends.py) names what couldn't be checked
    return model


def _why_empty(cfg, inv) -> str:
    """Why the inventory lists nothing, the first cause that holds: the list itself is out of reach, no folder is connected,
    one can't be opened, or there was no scan. "" when it lists something."""
    from diagnoser import inventory

    if inv.entries:
        return ""
    if not cfg.data_root.is_dir():
        return "records_gone"
    if not cfg.raw_roots:
        return "no_folder"
    if not all(p.is_dir() for p in cfg.raw_roots.values()):
        return "folder_gone"
    return "none_found" if inventory.ever_scanned(cfg.data_root / "private" / "inventory.json") else "not_scanned"


def inventory_model(cfg, *, listings: bool = True) -> dict:
    """The inventory as the page shows it: totals, the documents needing a profile, every file."""
    from diagnoser import formats, inventory, long_texts, pages

    root = cfg.data_root
    try:
        inv = inventory.Inventory.load_or_empty(root / "private" / "inventory.json")
        owners = inventory.root_owners(root)
    except UserError as exc:
        return {"error": str(exc)}
    names = dict(_profiles(root))
    rows = []
    for e in inv.entries.values():
        profile = inventory.profile_of(e, owners)
        rows.append({
            "e": e,
            "profile": profile,
            "kinds": inventory.kinds_brief(e),
            "choices": [*owners.get(e.root, [])] if len(owners.get(e.root, [])) >= 2 else [],
            "web_asset": pages.is_web_asset(e.kind, e.format),
        })
    rows.sort(key=lambda r: (r["profile"] or "", r["e"].root, r["e"].path))
    active_rows = [r for r in rows if not r["e"].missing]
    doc_rows = [r for r in active_rows if not r["web_asset"]]
    web_asset_rows = [r for r in active_rows if r["web_asset"]]
    missing_rows = [r for r in rows if r["e"].missing]
    missing_by_folder: dict[tuple[str, str], list[dict]] = {}
    for r in missing_rows:
        folder = inventory.folder_of(r["e"].path)
        missing_by_folder.setdefault((r["e"].root, folder), []).append(r)
    pictures: dict[tuple[str, str], list[dict]] = {}
    for r in active_rows:
        if r["e"].kind == pages.IMAGE:
            pictures.setdefault((r["e"].root, inventory.folder_of(r["e"].path)), []).append(r)
    picture_groups = [
        {"root": root_tok, "folder": folder, "entries": items, "undecided": sum(1 for r in items if r["e"].undecided_picture)}
        for (root_tok, folder), items in sorted(pictures.items())
    ]
    missing_groups = [
        {"root": root_tok, "folder": folder, "entries": items}
        for (root_tok, folder), items in sorted(
            missing_by_folder.items(),
            key=lambda kv: (kv[0][0], "" if kv[0][1] == "(top folder)" else kv[0][1]),
        )
    ]
    model = {
        "error": None,
        "count": len(inv.entries),
        "empty": _why_empty(cfg, inv),
        "classified": sum(1 for e in inv.entries.values() if e.classifier),
        "totals": inventory.totals(inv, owners),
        "kind_labels": inventory.KIND_LABELS,
        "names": names,
        "rows": doc_rows,
        "web_assets_count": len(web_asset_rows),
        "folders": inventory.folder_summary(inv, owners),
        "mixed": long_texts.one_a_file([r for r in doc_rows if r["choices"] and (r["e"].kind != pages.IMAGE or r["e"].is_document)]),
        "pending": len(inventory.needs_profile(inv, owners)),
        "one_listed": [
            {"root": tok, "name": cfg.raw_roots[tok].name if tok in cfg.raw_roots else tok, "person": who,
             "others": [t for t in owners[tok] if t != who]}
            for tok, who in sorted(owners.nobody_said.items()) if any(r["e"].root == tok and r["profile"] is None for r in doc_rows)
        ],
        "unowned": [
            {"root": tok, "name": cfg.raw_roots[tok].name if tok in cfg.raw_roots else tok, "files": n}
            for tok, n in inventory.unowned_folders(inv, owners).items()
        ],
        "picture_groups": picture_groups,
        "undecided_pictures": inventory.undecided_pictures(inv),
        "missing": missing_rows,
        "missing_groups": missing_groups,
        "listings": [],
    }
    if listings:
        model["listings"] = [
            x for x in [formats.describe_genome(cfg.genome_reports, cfg.exclude, cfg.exclude_patterns), *formats.describe_inbox(root)] if x
        ]
    return model


def create_app(state: ServeState) -> FastAPI:
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)

    async def checked(request: Request, call_next) -> Response:
        if request.headers.get("host") != state.host:
            return PlainTextResponse("Wrong host.", status_code=421)
        if request.method not in ("GET", "HEAD"):
            origin = request.headers.get("origin")
            if not (origin == state.origin or (origin is None and request.url.path == "/_reopen")):
                return PlainTextResponse("Wrong origin.", status_code=403)
        open_path = request.url.path in ("/_auth", "/_reopen")
        if state.needs_auth and not open_path and not state.valid_session(request.cookies.get(COOKIE)):
            return _closed(request, 403, "Sign-in needed", (
                "Open Diagnoser from its desktop shortcut. This window has no valid session."
            ))
        # Only an accepted request keeps the server alive; the two open paths are accepted by their own handlers.
        if not open_path:
            state.touch()
        pending = await _tour.before(state, request)  # the demo's tour: a step this request ends
        response = await call_next(request)
        if request.method not in ("GET", "HEAD"):
            upkeep.forget(state)  # a form may have changed what waits
        _tour.after(state, pending, response)
        if open_path and response.status_code < 400:
            state.touch()
        return response

    @app.middleware("http")
    async def protect(request: Request, call_next):
        try:
            response = await checked(request, call_next)
        except Exception as exc:  # left alone, uvicorn would print the traceback and answer without the headers below
            state.log(exc)
            response = _closed(request, 500, "Something went wrong", (
                f"This page couldn't be shown. For the details, look for the newest error file in {_logs_hint(state)}."
            ))
        response.headers.setdefault("Referrer-Policy", "same-origin")
        # Only chart routes (by script hash) and progressive-enhancement form pages (SCRIPT_CSP) keep their own CSP; everything else gets strict CSP.
        keep_trends_csp = request.url.path.startswith("/trends/") and "content-security-policy" in response.headers
        keep_script_csp = (
            response.status_code in (200, 422)
            and _SCRIPT_PAGE_PATH.fullmatch(request.url.path) is not None
            and response.headers.get("content-security-policy") == SCRIPT_CSP
        )
        from diagnoser.serve import briefs as _briefs

        keep_brief_csp = (
            response.status_code == 200
            and _briefs.PREVIEW_PATH.fullmatch(request.url.path) is not None
            and response.headers.get("content-security-policy") == _briefs.PREVIEW_CSP
        )
        if not (keep_trends_csp or keep_script_csp or keep_brief_csp):
            response.headers["Content-Security-Policy"] = CSP
        if (
            state.mode == "fixtures"
            and state.tour is not None
            and response.headers.get("content-type", "").startswith("text/html")
            and response.headers.get("content-security-policy") in (CSP, SCRIPT_CSP)
        ):  # on the demo only, a page with the tour's panel runs tour.js; real pages never get this
            response.headers["Content-Security-Policy"] = _tour.TOUR_CSP
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["X-Content-Type-Options"] = "nosniff"
        # The bundled chart library is named by its content hash, so the browser may keep it; nothing else is cached.
        immutable = request.url.path.startswith("/static/plotly-") and response.status_code == 200
        response.headers["Cache-Control"] = "public, max-age=31536000, immutable" if immutable else "no-store"
        response.headers["Cross-Origin-Opener-Policy"] = "same-origin"
        response.headers["Cross-Origin-Resource-Policy"] = "same-origin"
        return response

    @app.exception_handler(UserError)
    async def owner_can_fix(request: Request, exc: UserError):
        """A file the owner keeps by hand is malformed, and the route had nothing to show without it. The text is safe to show."""
        return _closed(request, 422, "This page can't be shown", f"{exc}.")

    @app.exception_handler(sqlite3.DatabaseError)
    async def cache_unreadable(request: Request, exc: sqlite3.DatabaseError):
        state.log(exc)
        return _closed(request, 503, "The records database can't be read", (
            "Press Update database on Setup, then reload this page. It makes a new database from your files. "
            f"If this comes back after that, look for the newest error file in {_logs_hint(state)}."
        ))

    @app.get("/_auth")
    async def auth(request: Request, t: str = ""):
        if state.take_token(t):
            response = RedirectResponse("/", status_code=302)
            response.set_cookie(COOKIE, state.new_session(), httponly=True, samesite="strict", path="/")
        elif state.valid_session(request.cookies.get(COOKIE)):
            response = RedirectResponse("/", status_code=302)
        else:
            response = _closed(request, 403, "Link expired", (
                "This link works once, within a minute. Open Diagnoser from its desktop shortcut again."
            ))
        response.headers["Referrer-Policy"] = "no-referrer"
        return response

    @app.post("/_reopen")
    async def reopen(to: str = ""):
        threading.Thread(target=state.reopen_window, args=(_tour.reopen_path(to),), daemon=True).start()
        return Response(status_code=204)

    @app.post("/_quit")
    async def quit_(request: Request):
        if state.shutdown is not None:
            threading.Timer(0.2, state.shutdown).start()
        return _closed(request, 200, "Stopped", "Diagnoser has stopped. You can close this window.")

    @app.post("/profile/switch")
    async def switch_profile(request: Request):
        form = await request.form()
        profile = str(form.get("profile") or "")
        raw_next = str(form.get("next") or "/")
        cfg = _load(state)
        tokens = [t for t, _ in _profiles(cfg.data_root)] if cfg is not None and cfg.data_root else []
        if profile not in tokens:
            return RedirectResponse("/", status_code=303)
        target = _safe_switch_target(raw_next, profile)
        resp = RedirectResponse(target, status_code=303)
        _set_profile_cookie(resp, profile)
        return resp

    async def keep_look(request: Request, cookie: str, field: str, allowed) -> RedirectResponse:
        """A look-only pick, kept in a cookie, then back to the same page. A value not in `allowed` clears it."""
        form = await request.form()
        value = str(form.get(field) or "")
        raw_next = str(form.get("next") or "/")
        try:
            cfg = _load(state)
            tokens = [t for t, _ in _profiles(cfg.data_root)] if cfg is not None and cfg.data_root else []
        except (ConfigError, OSError, tomllib.TOMLDecodeError, ValueError, AttributeError):
            tokens = []
        try:
            asked = (parse_qs(urlsplit(raw_next).query).get("profile") or [""])[0]
        except ValueError:  # a malformed path such as "//[x"; _safe_switch_target sends it home
            asked = ""
        profile = _resolve_profile(request, tokens, asked)
        target = _safe_switch_target(raw_next, profile)
        resp = RedirectResponse(target if profile else target.split("?", 1)[0], status_code=303)
        if value in allowed:
            resp.set_cookie(cookie, value, max_age=400 * 24 * 3600, httponly=True, samesite="strict", path="/")
        else:
            resp.delete_cookie(cookie, path="/", httponly=True, samesite="strict")
        return resp

    @app.post("/settings/theme")
    async def set_theme(request: Request):
        """Appearance only: a cookie the page reads for its colour scheme. No data, config or profile changes."""
        return await keep_look(request, THEME_COOKIE, "theme", THEMES)

    @app.post("/settings/text-size")
    async def set_text_size(request: Request):
        """Text size only: a cookie the page reads. No data, config or profile changes."""
        from diagnoser import trends

        return await keep_look(request, TEXT_COOKIE, "size", trends.TEXT_SCALES)

    def _render_home(
        request: Request,
        msg: str = "",
        profile: str = "",
        *,
        status: int = 200,
        home_note: dict | None = None,
        home_note_error: str | None = None,
        home_note_typed: dict | None = None,
        undo: str = "",
    ):
        from diagnoser import genome
        from diagnoser.serve import dashboard, loose_ends

        model = page_model(state)
        cfg = model.get("cfg")
        tokens = [t for t, _ in model["profiles"]]
        active = _resolve_profile(request, tokens, profile)
        try:
            samples = genome.samples(cfg.data_root) if cfg is not None and cfg.data_root else {}
        except (OSError, ValueError, AttributeError):
            samples = {}
        dash = dashboard.build_model(state, cfg, active, inv=model.get("inv"))
        loose = None
        if cfg is not None and not model.get("cfg_error"):
            enc = model.get("enc")
            blocked = not cfg.agent_settings.settled or bool(enc and cfg.portable and not enc.ok)
            loose = loose_ends.build(state, cfg, active, upkeep.reading(state, cfg, fresh=True), blocked)
        of_a_note = msg in ("checkin_logged", "note_issue_started")
        saved_here = of_a_note and cfg is not None and bool(cfg.data_root) and _has_checkin(cfg.data_root, active, undo)
        resp = _render(
            "index.html",
            status,
            message=MESSAGES.get(msg) if saved_here or not of_a_note else None,
            home_notice=state.pop_home_notice(),
            rebuild_notice=state.pop_rebuild_notice(),
            msg_key=msg,
            genome_samples=samples,
            dash=dash,
            loose=loose,
            marks=marks_page.home(state, cfg, active, undo if msg == "marks_seen" else "") if not model.get("cfg_error") else None,
            home_note=home_note,
            home_note_error=home_note_error,
            home_note_typed=home_note_typed,
            undo_checkin=undo if msg == "checkin_logged" and saved_here else "",
            tour_offer=_tour.offer(state, request, active),
            active_profile=active,
            nav=build_nav_context(state, request, cfg, active),
            **model,
        )
        if profile and profile in tokens:
            _set_profile_cookie(resp, profile)
        return resp

    @app.get("/")
    async def index(request: Request, msg: str = "", profile: str = "", undo: str = ""):
        return _render_home(request, msg=msg, profile=profile, undo=undo)

    @app.post("/home/scan-papers")
    def home_scan_papers(back: str = Form("")):
        """Add new papers, on Home and Review: look in the papers folders, then on to the page that shows what was found."""
        from diagnoser import inventory, setup_page

        here = "/review" if back == "review" else "/"

        cfg = _load(state)
        if cfg is None or cfg.data_root is None:
            return RedirectResponse("/?msg=noconfig", status_code=303)
        if not state.run_lock.acquire(blocking=False):
            state.set_home_notice("warn", "Another setup task is already running. Wait a moment and try again.")
            return RedirectResponse(here, status_code=303)
        try:
            setup_page.run_inventory_action(state, cfg)
            preview = setup_page.preview_extract(cfg)
            inv = inventory.Inventory.load_or_empty(cfg.data_root / "private" / "inventory.json")
            owners = inventory.root_owners(cfg.data_root)
            waiting_author = setup_page.waiting_for_owner(cfg.data_root, inv)
            if preview.total_ready > 0 or preview.unmapped_csv > 0 or waiting_author > 0 or preview.refused:
                return RedirectResponse("/setup/run/extract", status_code=303)
            if inventory.unowned_folders(inv, owners):
                return RedirectResponse("/inventory#whose-folder", status_code=303)
            if inventory.needs_profile(inv, owners):
                return RedirectResponse("/inventory#assign", status_code=303)
            if inventory.undecided_pictures(inv):  # a photo of a paper is read only once the owner says it is one
                return RedirectResponse("/inventory#pictures", status_code=303)
            state.set_home_notice(*setup_page.nothing_new(state.ctx, cfg, preview))
            return RedirectResponse(here, status_code=303)
        except GateRefused as exc:
            plain, _ = setup_page.explain_error(
                state.ctx, cfg, str(exc), action="inventory", status_code=403, is_fixtures=(state.mode == "fixtures"),
            )
            state.set_home_notice("fail", plain)
            return RedirectResponse(here, status_code=303)
        except UserError as exc:
            plain, _ = setup_page.explain_error(
                state.ctx, cfg, str(exc), action="inventory", status_code=422, is_fixtures=(state.mode == "fixtures"),
            )
            state.set_home_notice("warn", plain)
            return RedirectResponse(here, status_code=303)
        except Exception as exc:
            state.log(exc)
            state.set_home_notice("fail", "Couldn't check your folders for new papers. Try again from Setup.")
            return RedirectResponse(here, status_code=303)
        finally:
            state.run_lock.release()

    @app.post("/home/quick-note/{profile}")
    async def home_quick_note(profile: str, request: Request):
        from diagnoser import issues, phone_queue, safety_rules

        cfg = _load(state)
        if cfg is None or not cfg.data_root or profile not in [t for t, _ in _profiles(cfg.data_root)]:
            return RedirectResponse("/", status_code=303)
        form = {k: v for k, v in (await request.form()).items() if isinstance(v, str)}
        action = form.get("action")

        def draft(text: str, form_id: str) -> dict | None:
            """The note read into a check-in's fields; None when the files it is read against can't be read."""
            try:
                return phone_queue.draft_quick_note(cfg.data_root, profile, text) | {"form_id": form_id}
            except (UserError, OSError):
                return None

        if action == "draft":
            text = " ".join((form.get("note") or "").split())
            if not text:
                return _render_home(request, profile=profile, status=422, home_note_error="Type a quick note first")
            draft_model = draft(text, secrets.token_hex(8))
            if draft_model is None:
                return _render_home(
                    request,
                    profile=profile,
                    status=422,
                    home_note_error="your files couldn't be read; your note is still below, so try again",
                    home_note_typed={"notes": text},
                )
            return _render_home(request, profile=profile, status=200, home_note=draft_model)
        if action == "confirm":
            form_id = form.get("form_id") or ""
            try:
                book = issues.load(cfg.data_root, profile)
                issue_id = str(form.get("issue_id") or "")
                if issue_id == "new":
                    saved = issues.note_on_a_new_issue(cfg.data_root, profile, form, cfg.machine_id,
                                                       form_id if re.fullmatch(r"[0-9a-f]{16}", form_id) else secrets.token_hex(8))
                    _auto_rebuild(state, cfg)
                    return RedirectResponse(f"/?profile={profile}&msg=note_issue_started&undo={saved}#home-quick-note", status_code=303)
                if (profile, issue_id) not in book.issues:
                    raise UserError("pick the issue this note is about")
                sent = {"form_id": form_id} if re.fullmatch(r"[0-9a-f]{16}", form_id) else {}
                checkin = issues.checkin_event(cfg.data_root, issue_id, form, None, **sent)
                checkin_id = issues.already_logged(cfg.data_root, profile, book, checkin)
                if checkin_id is None:
                    issues._write(cfg.data_root, book, profile, cfg.machine_id, [], checkin)
                    checkin_id = checkin["id"]
            except (UserError, OSError) as exc:
                reason = str(exc) if isinstance(exc, UserError) else "a file couldn't be read or written; try again"
                return _render_home(
                    request,
                    profile=profile,
                    status=422,
                    home_note=draft(form.get("notes") or "", form_id),
                    home_note_error=reason,
                    # `ticked`: the warning-sign boxes' own words, for when there is no draft to show them ticked in
                    home_note_typed=form | {"ticked": safety_rules.labels(k for k in safety_rules.SIGNS if form.get(safety_rules.SIGN_FIELD + k))},
                )
            _auto_rebuild(state, cfg)
            return RedirectResponse(f"/?profile={profile}&msg=checkin_logged&undo={checkin_id}#home-quick-note", status_code=303)
        return RedirectResponse(f"/?profile={profile}#home-quick-note", status_code=303)

    @app.post("/settings/profile")
    async def save_profile_settings(request: Request):
        from diagnoser import genome

        cfg = _load(state)
        if cfg is None or not cfg.data_root:
            return RedirectResponse("/", status_code=303)
        form = await request.form()
        profile = str(form.get("profile") or "")
        sample = str(form.get("genome_sample") or "")
        try:
            genome.set_sample(cfg.data_root, profile, sample)
        except UserError as exc:
            return _closed(request, 422, "Not saved", f"{exc}.")
        return RedirectResponse("/?msg=profile_saved", status_code=303)

    @app.post("/settings/agent-data")
    async def confirm_agent_data(request: Request):
        form = await request.form()
        cfg = _load(state)
        if cfg is None:
            return RedirectResponse("/?msg=noconfig", status_code=303)
        if form.get("claude_training_off") != "on" or form.get("antigravity_telemetry_off") != "on":
            return RedirectResponse("/?msg=both", status_code=303)
        cfg.agent_settings.claude_training_off = True
        cfg.agent_settings.antigravity_telemetry_off = True
        cfg.agent_settings.confirmed_at = datetime.now(timezone.utc).replace(microsecond=0).isoformat()
        cfg.agent_settings.not_used = False
        state.ctx.save(cfg)
        return RedirectResponse("/?msg=confirmed", status_code=303)

    @app.post("/settings/agent-data/not-used")
    async def agent_data_not_used():
        cfg = _load(state)
        if cfg is None:
            return RedirectResponse("/?msg=noconfig", status_code=303)
        cfg.agent_settings.claude_training_off = False
        cfg.agent_settings.antigravity_telemetry_off = False
        cfg.agent_settings.confirmed_at = None
        cfg.agent_settings.not_used = True
        state.ctx.save(cfg)
        return RedirectResponse("/?msg=agent_not_used", status_code=303)

    @app.post("/settings/agent-data/revoke")
    async def revoke_agent_data():
        cfg = _load(state)
        if cfg is None:
            return RedirectResponse("/?msg=noconfig", status_code=303)
        cfg.agent_settings.claude_training_off = False
        cfg.agent_settings.antigravity_telemetry_off = False
        cfg.agent_settings.confirmed_at = None
        cfg.agent_settings.not_used = False
        state.ctx.save(cfg)
        return RedirectResponse("/?msg=revoked", status_code=303)

    def next_for_papers(cfg) -> tuple[str, str] | None:
        """(address, button) to go on with new papers after an answer on Inventory, or None when none waits."""
        from diagnoser import inventory, setup_page

        try:
            inv = inventory.Inventory.load_or_empty(cfg.data_root / "private" / "inventory.json")
            owners = inventory.root_owners(cfg.data_root)
            papers = setup_page.new_papers(cfg, inv, owners)
            if papers.unread or papers.unmapped:
                return "/setup/run/extract", "Next: go on to your new papers"
            if inventory.unowned_folders(inv, owners):
                return "/inventory#whose-folder", "Next: say whose folder it is"
            if inventory.needs_profile(inv, owners):
                return "/inventory#assign", "Next: say whose each paper is"
            if inventory.undecided_pictures(inv):
                return "/inventory#pictures", "Next: say which pictures are papers"
        except (UserError, OSError, AttributeError):  # no data root, or a file that can't be read
            pass
        return None

    @app.get("/inventory")
    def inventory_page(request: Request, msg: str = "", move: str = "", who: str = ""):
        cfg = _load(state)
        message = MESSAGES.get(msg)
        if msg == "folder_header" and cfg is not None and cfg.data_root and re.fullmatch(r"[a-z0-9]{1,16}", who):
            from diagnoser import setup_page

            said = setup_page.header_problem(cfg.data_root, who)  # read again: it may be corrected already
            message = ("fail", f"Whose papers are in that folder wasn't saved. {said}") if said else MESSAGES["folder_failed"]
        model = {"mode": state.mode, "cfg": cfg, "inv": None, "picked": move}
        if cfg is not None and cfg.data_root:
            from diagnoser import whose_peek

            inv = model["inv"] = inventory_model(cfg)
            if not inv.get("error"):
                model["printed"] = whose_peek.look(cfg, [r["e"] for r in inv["mixed"] if r["profile"] is None])
        return _render("inventory.html", message=message, next_step=next_for_papers(cfg) if msg in ("assigned", "papers_moved", "papers_back", "papers_mixed", "papers_partly", "pictures_saved", "folder_saved") else None, nav=build_nav_context(state, request, cfg), **model)

    def give_papers(cfg, choices: dict[str, str], picked: bool = False) -> str:
        """Whose papers are, as the person said it on Inventory. Returns the message to show."""
        from diagnoser import not_mine, verifylock

        done = not_mine.give(cfg.data_root, choices, cfg.machine_id, picked=picked, failed=state.log)
        if done.moved or done.back:  # whatever happened to the others
            verifylock.hold(cfg.data_root, cfg.machine_id)
            _auto_rebuild(state, cfg)
        if done.refused:
            return "papers_partly" if done.changed else "papers_stay"
        if done.moved:
            return "papers_moved" if not done.back else "papers_mixed"
        return "papers_back" if done.back else "assigned" if done.changed else "unchanged"

    @app.post("/inventory/move")
    async def move_papers(request: Request):
        """Papers of the "Every file" list to another person, read or not."""
        form = await request.form(max_fields=MAX_FIELDS)
        cfg = _load(state)
        if cfg is None or cfg.data_root is None:
            return RedirectResponse("/inventory?msg=noconfig", status_code=303)
        picked = [v for v in form.getlist("pick") if isinstance(v, str)]
        to = str(form.get("to") or "")
        if not picked or not to:
            return RedirectResponse("/inventory?msg=papers_unpicked#files", status_code=303)
        try:
            msg = await run_in_threadpool(give_papers, cfg, dict.fromkeys(picked, to), True)
        except (UserError, OSError) as exc:
            state.log(exc)
            msg = "papers_failed"
        return RedirectResponse(f"/inventory?msg={msg}", status_code=303)

    @app.post("/inventory/one-persons")
    async def one_persons_folder(request: Request):
        """A folder that one person listed holds nobody else's papers: its papers aren't asked about."""
        from diagnoser import setup_page

        form = await request.form()
        cfg = _load(state)
        if cfg is None or cfg.data_root is None:
            return RedirectResponse("/inventory?msg=noconfig", status_code=303)
        try:
            setup_page.one_persons_folder(cfg.data_root, str(form.get("root") or ""))
        except setup_page.HeaderNotFound as exc:
            return RedirectResponse(f"/inventory?msg=folder_header&who={exc.token}", status_code=303)
        except (UserError, OSError) as exc:
            state.log(exc)
            return RedirectResponse("/inventory?msg=folder_failed", status_code=303)
        return RedirectResponse("/inventory?msg=folder_saved", status_code=303)

    @app.post("/inventory/assign")
    async def assign_profiles(request: Request):
        from diagnoser import inventory

        form = await request.form(max_fields=MAX_FIELDS)
        cfg = _load(state)
        if cfg is None or cfg.data_root is None:
            return RedirectResponse("/inventory?msg=noconfig", status_code=303)
        rest = str(form.get("rest") or "")  # whose the papers are that no answer of their own was given for
        choices: dict[str, str | None] = {}
        for key, value in form.multi_items():
            m = _DOC_FIELD.fullmatch(key)
            if m and isinstance(value, str):
                choices[m.group(1)] = value or rest or None
        try:
            cleared = inventory.assign_profiles(cfg.data_root, {d: None for d, who in choices.items() if who is None})
            msg = await run_in_threadpool(give_papers, cfg, {d: who for d, who in choices.items() if who is not None})
        except UserError:
            return RedirectResponse("/inventory", status_code=303)
        except OSError as exc:
            state.log(exc)
            return RedirectResponse("/inventory?msg=papers_failed", status_code=303)
        return RedirectResponse(f"/inventory?msg={'assigned' if cleared and msg == 'unchanged' else msg}", status_code=303)

    @app.post("/inventory/whose-folder")
    async def whose_folder(request: Request):
        """Whose papers are in a folder that is nobody's yet. Like whose a document is, only the page records it."""
        from diagnoser import setup_page

        form = await request.form()
        cfg = _load(state)
        if cfg is None or cfg.data_root is None:
            return RedirectResponse("/inventory?msg=noconfig", status_code=303)
        people = [v for v in form.getlist("person") if isinstance(v, str)]
        if not people:
            return RedirectResponse("/inventory?msg=folder_unpicked#whose-folder", status_code=303)
        try:
            setup_page.give_folder(cfg.data_root, cfg, str(form.get("root") or ""), people)
        except setup_page.HeaderNotFound as exc:
            return RedirectResponse(f"/inventory?msg=folder_header&who={exc.token}#whose-folder", status_code=303)
        except (UserError, OSError) as exc:
            state.log(exc)
            return RedirectResponse("/inventory?msg=folder_failed#whose-folder", status_code=303)
        return RedirectResponse("/inventory?msg=folder_saved", status_code=303)

    @app.post("/inventory/pictures")
    async def decide_pictures(request: Request):
        """The owner's word on which pictures are documents. Only this route records it: until then nothing reads one."""
        from diagnoser import inventory

        form = await request.form(max_fields=MAX_FIELDS)
        cfg = _load(state)
        if cfg is None or cfg.data_root is None:
            return RedirectResponse("/inventory?msg=noconfig", status_code=303)
        rest = inventory.PICTURE_OTHER if form.get("rest") == inventory.PICTURE_OTHER else None
        choices: dict[str, str | None] = {}
        for key, value in form.multi_items():
            m = _PICTURE_FIELD.fullmatch(key)
            if m and isinstance(value, str):
                choices[m.group(1)] = value or rest
        try:
            changed = inventory.decide_pictures(cfg.data_root, choices)
        except (UserError, OSError):
            return RedirectResponse("/inventory?msg=unchanged#pictures", status_code=303)
        return RedirectResponse(f"/inventory?msg={'pictures_saved' if changed else 'unchanged'}#pictures", status_code=303)

    @app.get("/inventory/picture/{doc_id}.png")
    async def inventory_picture(doc_id: str):
        """A picture's first page, redrawn from its pixels on this computer, so the owner can tell what it is."""
        from diagnoser import inventory, pages, review

        cfg = _load(state)
        try:
            entry = inventory.Inventory.load_or_empty(cfg.data_root / "private" / "inventory.json").entries.get(doc_id) if cfg and cfg.data_root else None
            if entry is None or entry.kind != pages.IMAGE:
                return PlainTextResponse("Not found.", status_code=404)
            png = review.page_png(cfg, doc_id, 1)
        except UserError as exc:
            return PlainTextResponse(f"This picture can't be shown: {exc}.", status_code=404)
        except Exception as exc:
            state.log(exc)
            return PlainTextResponse("This picture can't be shown: its file couldn't be read.", status_code=404)
        return Response(png, media_type="image/png")

    @app.post("/inventory/forget-missing")
    async def forget_missing_files(request: Request):
        from diagnoser import inventory

        form = await request.form()
        cfg = _load(state)
        if cfg is None or cfg.data_root is None:
            return RedirectResponse("/inventory?msg=noconfig", status_code=303)
        scope = str(form.get("scope") or "")
        root_token = str(form.get("root") or "")
        folder = str(form.get("folder") or "")
        doc_id = str(form.get("doc_id") or "")
        try:
            if scope == "all":
                removed = inventory.forget_missing(cfg.data_root, all_missing=True)
            elif scope == "folder" and root_token and folder:
                removed = inventory.forget_missing(cfg.data_root, root_token=root_token, folder=folder)
            elif doc_id:
                removed = inventory.forget_missing(cfg.data_root, doc_ids=[doc_id])
            else:
                removed = 0
        except (UserError, OSError):
            return RedirectResponse("/inventory?msg=unchanged#missing", status_code=303)
        return RedirectResponse(f"/inventory?msg={'missing_forgotten' if removed else 'unchanged'}#missing", status_code=303)

    @app.get("/review")
    async def review_queue_page(request: Request, msg: str = "", undo: str = "", ruled: str = "", marks: str = "", charts: str = ""):
        from diagnoser import note_reading, review

        cfg = _load(state)
        auto_read = bool(cfg.auto_read_digital_labs) if cfg is not None else False
        items = review.queue_items(cfg.data_root, auto_read=auto_read) if cfg is not None and cfg.data_root else []
        dismissed = review.dismissed_items(cfg.data_root) if cfg is not None and cfg.data_root else []
        local_notes = note_reading.verified_notes(cfg.data_root) if cfg is not None and cfg.data_root else []
        sample_rows = review.sample_items(cfg.data_root, auto_read=auto_read, cfg=cfg) if cfg is not None and cfg.data_root else []
        progress = (
            review.progress_counts(cfg.data_root, auto_read=auto_read)
            if cfg is not None and cfg.data_root
            else {"verified": 0, "waiting": 0, "total": 0, "skipped": 0}
        )
        notice = state.pop_rebuild_notice()
        scan_notice = state.pop_home_notice()  # Add new papers, pressed here, found nothing or couldn't look
        nav = build_nav_context(state, request, cfg)
        people = bool(cfg is not None and cfg.data_root and _profiles(cfg.data_root))
        if cfg is not None and cfg.data_root:
            nav["skipped"] = skipped.with_review_files(nav["skipped"], cfg.data_root)
        if items:
            return _render(
                "review_queue.html",
                mode=state.mode,
                cfg=cfg,
                items=items,
                sample_rows=sample_rows,
                progress=progress,
                message=MESSAGES.get(msg),
                rebuild_notice=notice,
                scan_notice=scan_notice,
                people=people,
                error=None,
                nav=nav,
                dismissed=dismissed,
                local_notes=local_notes,
                undo=_undo_doc(undo) if msg in _UNDOABLE else "",
                ruled=_undo_doc(ruled),
                marked=marks_page.after_verify(state, cfg, marks),
                chart_offer=chart_offer.after_verify(state, cfg, charts),
            )
        return _render(
            "review_done.html",
            mode=state.mode,
            cfg=cfg,
            sample_rows=sample_rows,
            progress=progress,
            message=MESSAGES.get(msg),
            rebuild_notice=notice,
            scan_notice=scan_notice,
            people=people,
            error=None,
            nav=nav,
            dismissed=dismissed,
            local_notes=local_notes,
            undo=_undo_doc(undo) if msg in _UNDOABLE else "",
            ruled=_undo_doc(ruled),
            marked=marks_page.after_verify(state, cfg, marks),
            chart_offer=chart_offer.after_verify(state, cfg, charts),
        )

    @app.get("/review/next")
    async def review_next(msg: str = "", undo: str = "", ruled: str = "", marks: str = "", charts: str = ""):
        from diagnoser import review

        cfg = _load(state)
        q = review.queue(cfg.data_root, auto_read=bool(cfg.auto_read_digital_labs)) if cfg is not None and cfg.data_root else []
        suffix = f"?msg={msg}" if msg in MESSAGES else ""
        if suffix and msg in _UNDOABLE and _undo_doc(undo):
            suffix += f"&undo={undo}"
        if suffix and _undo_doc(ruled):
            suffix += f"&ruled={ruled}"
        if suffix and _undo_doc(marks):
            suffix += f"&marks={marks}"
        if suffix and _undo_doc(charts):
            suffix += f"&charts={charts}"
        if q:
            return RedirectResponse(f"/review/{q[0][0]}/{q[0][1]}{suffix}", status_code=303)
        return RedirectResponse(f"/review{suffix}", status_code=303)

    @app.get("/review/{profile}/{doc_id}")
    async def review_doc(request: Request, profile: str, doc_id: str, msg: str = "", undo: str = "", ruled: str = "", marks: str = "", charts: str = "", view: str = ""):
        from diagnoser import review, setup_page

        cfg = _load(state)
        if cfg is None or not cfg.data_root or not _REVIEW_DOC.fullmatch(f"{profile}/{doc_id}"):
            return RedirectResponse("/review", status_code=303)
        try:
            model = review.screen(cfg.data_root, profile, doc_id, cfg=cfg)
        except UserError:
            return RedirectResponse("/review", status_code=303)
        lock = verifylock.other(cfg.data_root, cfg.machine_id)  # only read: a GET writes nothing, a save or verify takes it
        return _render(
            "review.html",
            mode=state.mode,
            message=MESSAGES.get(msg),
            rebuild_notice=state.pop_rebuild_notice(),
            error=None,
            lock=lock,
            reextract=setup_page.reextract_state(cfg.data_root, profile, doc_id),
            nav=build_nav_context(state, request, cfg, profile),
            undo=_undo_doc(undo) if msg in _UNDOABLE else "",
            ruled=_undo_doc(ruled),
            marked=marks_page.after_verify(state, cfg, marks),
            chart_offer=chart_offer.after_verify(state, cfg, charts, f"/review/{profile}/{doc_id}"),
            show_all=view == "all",
            **model,
        )

    @app.post("/review/{profile}/{doc_id}")
    async def review_save(profile: str, doc_id: str, request: Request):
        from diagnoser import date_settle, review, sending

        cfg = _load(state)
        if cfg is None or not cfg.data_root or not _REVIEW_DOC.fullmatch(f"{profile}/{doc_id}"):
            return RedirectResponse("/review", status_code=303)
        form = {k: v for k, v in (await request.form(max_fields=MAX_FIELDS)).multi_items() if isinstance(v, str)}
        form.setdefault("drawn_from", "")  # a form that doesn't say which record it was drawn from is refused too

        def refused(exc: review.RecordChanged):
            return _render(
                "review.html", 409, mode=state.mode, message=None, error=str(exc), error_prefix="Not saved: ", lock=None,
                nav=build_nav_context(state, request, cfg, profile), **review.refused_screen(cfg.data_root, profile, doc_id, form),
            )

        action = form.get("action")
        # "Open them all" and "Show doubtful rows only": the draft is saved, and the page comes back with those rows open or folded.
        show_all = action == "draft_all"
        if action != "dismiss":  # that names no row and saves nothing typed
            try:
                review.check_page(cfg.data_root, profile, doc_id, form)
            except review.RecordChanged as exc:
                return refused(exc)
        verifylock.hold(cfg.data_root, cfg.machine_id)
        try:
            if action == "verify" and form.get("whose") == "other":
                review.save_draft(cfg.data_root, profile, doc_id, form)
                return RedirectResponse(f"/review/{profile}/{doc_id}/not-mine", status_code=303)
            if action == "verify":
                ev = review.verify(cfg.data_root, profile, doc_id, form, cfg.machine_id, cfg=cfg)
                try:  # the author the owner just confirmed is the one a later send goes by
                    sending.keep_author(cfg.data_root, doc_id, form.get("authored_by"))
                except (UserError, OSError) as exc:
                    state.log(exc)
                _auto_rebuild(state, cfg)
                msg_key = "revised" if ev["revision"] > 1 else "verified"
                if paper_meds.waits(state, cfg, profile, doc_id):  # its medicines beside the list, then the next paper
                    target = f"{paper_meds.path(profile, doc_id)}?msg={'paper_verified' if msg_key == 'verified' else msg_key}"
                elif dx_page.waits(state, cfg, profile, doc_id):  # then the diagnoses it names, beside the person's issues
                    target = f"{dx_page.path(profile, doc_id)}?msg={'dx_verified' if msg_key == 'verified' else msg_key}"
                elif review.queue(cfg.data_root, auto_read=bool(cfg.auto_read_digital_labs)):
                    target = f"/review/next?msg={msg_key}"
                else:
                    target = f"/review?msg={msg_key}"
                if review.ruled_out(cfg.data_root, profile, doc_id):
                    target += f"&ruled={profile}/{doc_id}"
                if marks_page.after_verify(state, cfg, f"{profile}/{doc_id}"):
                    target += f"&marks={profile}/{doc_id}"
                if chart_offer.after_verify(state, cfg, f"{profile}/{doc_id}"):
                    target += f"&charts={profile}/{doc_id}"
                return RedirectResponse(target, status_code=303)
            if action == "dismiss":
                review.dismiss(cfg.data_root, profile, doc_id, cfg.machine_id, reason=form.get("reason", ""))
                _auto_rebuild(state, cfg)
                target = "/review/next" if review.queue(cfg.data_root, auto_read=bool(cfg.auto_read_digital_labs)) else "/review"
                return RedirectResponse(f"{target}?msg=dismissed&undo={profile}/{doc_id}", status_code=303)
            if action == "apply_date":
                review.apply_candidate_date(cfg.data_root, profile, doc_id, form, form.get("picked_doc_date", ""))
                return RedirectResponse(f"/review/{profile}/{doc_id}?msg=date_applied", status_code=303)
            if action and action.startswith("add_line-"):
                table = review.add_line(cfg.data_root, profile, doc_id, form, action.removeprefix("add_line-"))
                return RedirectResponse(f"/review/{profile}/{doc_id}?msg=line_added#add-{table}", status_code=303)
            if action in ("read_month_first", "read_day_first"):
                order = action.removeprefix("read_")
                if review.said_only_the_order(cfg.data_root, profile, doc_id, form) and date_settle.switch(cfg.data_root, profile, doc_id, order, cfg):
                    _auto_rebuild(state, cfg)
                    waiting = review.queue(cfg.data_root, auto_read=bool(cfg.auto_read_digital_labs))
                    if (profile, doc_id) in waiting:  # some of its rows still need a person
                        return RedirectResponse(f"/review/{profile}/{doc_id}?msg=order_auto_read_part", status_code=303)
                    return RedirectResponse(f"/review{'/next' if waiting else ''}?msg=order_auto_read", status_code=303)
                review.apply_date_order(cfg.data_root, profile, doc_id, form, order)
                return RedirectResponse(f"/review/{profile}/{doc_id}?msg=order_applied", status_code=303)
            review.save_draft(cfg.data_root, profile, doc_id, form)
            if (term := form.get("term", "").strip()) and action in ("draft", "draft_all", "draft_doubtful"):
                # Enter in "Text to mask" presses the review form's Save draft: keep the text there, and mask nothing yet.
                return _render(
                    "review.html", 200, mode=state.mode, lock=None, mask_term=term, mask_field=form.get("field", ""), show_all=show_all,
                    message=("ok", "Draft saved. Nothing is masked yet: press Mask this everywhere to add the text in its box to the privacy list."),
                    nav=build_nav_context(state, request, cfg, profile), **review.screen(cfg.data_root, profile, doc_id, cfg=cfg),
                )
        except review.RecordChanged as exc:
            return refused(exc)
        except (UserError, OSError) as exc:
            # Keep what was typed, and show the screen again with the reason (rendered here, never put in a URL).
            # An OSError's text can hold a path, so it gets a fixed message.
            reason = str(exc) if isinstance(exc, UserError) else "a file couldn't be written; try again"
            try:
                try:
                    review.save_draft(cfg.data_root, profile, doc_id, form)
                    model = review.screen(cfg.data_root, profile, doc_id, cfg=cfg)
                except OSError:
                    reason += ". The draft couldn't be saved: what you typed is only in the fields below, so keep this page open until a save works"
                    model = review.screen(cfg.data_root, profile, doc_id, typed=form, cfg=cfg)
            except review.RecordChanged as exc2:
                return refused(exc2)
            except UserError:
                reason += ". The staging file couldn't be read: what you typed is only in the fields below, so keep this page open until a save works"
                model = review.fallback_screen(profile, doc_id, form)
            return _render(
                "review.html",
                422,
                mode=state.mode,
                message=None,
                error=reason,
                lock=None,
                show_all=show_all,
                nav=build_nav_context(state, request, cfg, profile),
                **model,
            )
        if action in ("draft_all", "draft_doubtful"):
            return RedirectResponse(f"/review/{profile}/{doc_id}?msg=draft{'&view=all' if show_all else ''}#rows-shown", status_code=303)
        return RedirectResponse(f"/review/{profile}/{doc_id}?msg=draft", status_code=303)

    @app.post("/review/{profile}/{doc_id}/reextract")
    async def review_reextract(profile: str, doc_id: str, request: Request):
        from diagnoser import review, setup_page

        cfg = _load(state)
        if cfg is None or not cfg.data_root or not _REVIEW_DOC.fullmatch(f"{profile}/{doc_id}"):
            return RedirectResponse("/review", status_code=303)
        error, status = None, 422
        if not state.run_lock.acquire(blocking=False):
            error, status = "Another task is already running. Wait a moment and try again.", 409
        else:
            try:
                setup_page.run_reextract_action(state, cfg, profile, doc_id)
            except GateRefused as exc:
                error, status = str(exc), 403
            except UserError as exc:
                error = str(exc)
            except Exception as exc:
                state.log(exc)
                error, status = "The re-extract couldn't finish; look for the newest error file in the logs folder.", 500
            finally:
                state.run_lock.release()
        if error is None:
            return RedirectResponse(f"/review/{profile}/{doc_id}?msg=reextracted", status_code=303)
        try:
            model = review.screen(cfg.data_root, profile, doc_id, cfg=cfg)
        except UserError:
            return RedirectResponse("/review", status_code=303)
        return _render(
            "review.html", status, mode=state.mode, message=None, error=error, error_prefix="Not re-extracted: ", lock=None,
            nav=build_nav_context(state, request, cfg, profile), **model,
        )

    @app.post("/review/{profile}/{doc_id}/mask")
    async def review_mask(profile: str, doc_id: str, request: Request):
        from diagnoser import review

        cfg = _load(state)
        if cfg is None or not cfg.data_root or not _REVIEW_DOC.fullmatch(f"{profile}/{doc_id}"):
            return RedirectResponse("/review", status_code=303)
        form = {k: v for k, v in (await request.form(max_fields=MAX_FIELDS)).multi_items() if isinstance(v, str)}
        form.setdefault("drawn_from", "")
        term = form.get("term", "")
        field = form.get("field", "")
        rows_sent = form.get("action") == "mask"  # the review form's button: what was typed in the rows comes with it
        try:
            review.check_page(cfg.data_root, profile, doc_id, form)
        except review.RecordChanged as exc:
            return _render(
                "review.html", 409, mode=state.mode, message=None, error_prefix="Not masked: ", lock=None, mask_term=term, mask_field=field,
                error=f"{exc}. Nothing was masked either: open the document as it is now, then type the text to mask again"
                if rows_sent else
                "This document changed since you opened this page, so nothing was written. It is shown below as it is now, "
                "with your text still in the box: press Mask this everywhere again. Fields you had changed and not saved aren't "
                "shown; your browser's Back button may still have them",
                nav=build_nav_context(state, request, cfg, profile),
                **(review.refused_screen(cfg.data_root, profile, doc_id, form) if rows_sent else review.screen(cfg.data_root, profile, doc_id, cfg=cfg)),
            )
        verifylock.hold(cfg.data_root, cfg.machine_id)
        try:
            if rows_sent:  # kept as a draft first, so the masking below reaches what was typed by the same rules as the rest
                try:
                    review.save_draft(cfg.data_root, profile, doc_id, form)
                except OSError as exc:  # nothing is masked yet, so what was typed can be shown again as it was
                    state.log(exc)
                    return _render(
                        "review.html", 422, mode=state.mode, message=None, lock=None, error_prefix="Not masked: ",
                        error="a file couldn't be written; what you typed is only in the fields below, so keep this page open and try again",
                        nav=build_nav_context(state, request, cfg, profile), **review.screen(cfg.data_root, profile, doc_id, typed=form, cfg=cfg),
                    )
            res = review.mask_and_rescrub(cfg.data_root, profile, term, field, cfg.machine_id)
        except (UserError, OSError) as exc:
            if isinstance(exc, OSError):
                state.log(exc)
            verified_updated = getattr(exc, "verified_updated", 0)
            if verified_updated > 0:
                _auto_rebuild(state, cfg)
                rebuild_notice = state.pop_rebuild_notice()
            else:
                rebuild_notice = None
            reason = str(exc) if isinstance(exc, UserError) else "the privacy list or a record couldn't be updated; try again"
            try:
                model = review.screen(cfg.data_root, profile, doc_id, cfg=cfg)
            except UserError:
                return _closed(request, 422, "Not updated", reason)
            return _render(
                "review.html",
                422,
                mode=state.mode,
                message=None,
                rebuild_notice=rebuild_notice,
                error=reason,
                lock=None,
                nav=build_nav_context(state, request, cfg, profile),
                **model,
            )
        n = res["staged_updated"] + res["verified_updated"]
        counts_msg = f"Now hidden in {n} paper{'' if n == 1 else 's'} Diagnoser had already read." if n else "No paper that Diagnoser had already read needed a change."
        if res["verified_updated"] > 0:
            _auto_rebuild(state, cfg)
            rb = state.pop_rebuild_notice()
            if rb and rb[0] == "warn":
                state.set_rebuild_notice("warn", f"{counts_msg} {rb[1]}")
            else:
                state.set_rebuild_notice("ok", counts_msg)
        else:
            state.set_rebuild_notice("ok", counts_msg)
        if note := review.emptied_note(res["emptied"]):
            state.add_rebuild_notice("warn", note)
        return RedirectResponse(f"/review/{profile}/{doc_id}?msg=masked_saved", status_code=303)

    @app.get("/review/{profile}/{doc_id}/ai-view")
    async def review_ai_view(request: Request, profile: str, doc_id: str):
        from diagnoser import review

        cfg = _load(state)
        if cfg is None or not cfg.data_root or not _REVIEW_DOC.fullmatch(f"{profile}/{doc_id}"):
            return PlainTextResponse("Not found.", status_code=404)
        try:
            model = review.ai_preview(cfg.data_root, state.ctx.cache_db, profile, doc_id)
        except FileNotFoundError:
            return PlainTextResponse("Not found.", status_code=404)
        return _render(
            "review_ai.html",
            mode=state.mode,
            nav=build_nav_context(state, request, cfg, profile),
            **model,
        )

    @app.post("/review/{profile}/{doc_id}/dismiss")
    async def review_dismiss(profile: str, doc_id: str, request: Request):
        from diagnoser import review

        cfg = _load(state)
        if cfg is None or not cfg.data_root or not _REVIEW_DOC.fullmatch(f"{profile}/{doc_id}"):
            return RedirectResponse("/review", status_code=303)
        form = {k: v for k, v in (await request.form()).multi_items() if isinstance(v, str)}
        verifylock.hold(cfg.data_root, cfg.machine_id)
        try:
            review.dismiss(cfg.data_root, profile, doc_id, cfg.machine_id, reason=form.get("reason", ""))
        except (UserError, OSError) as exc:
            if isinstance(exc, OSError):
                state.log(exc)
            reason = str(exc) if isinstance(exc, UserError) else "the staging file couldn't be updated; try again"
            items = review.queue_items(cfg.data_root, auto_read=bool(cfg.auto_read_digital_labs))
            progress = review.progress_counts(cfg.data_root, auto_read=bool(cfg.auto_read_digital_labs))
            tpl = "review_queue.html" if items else "review_done.html"
            return _render(
                tpl,
                422,
                mode=state.mode,
                cfg=cfg,
                items=items,
                progress=progress,
                message=None,
                rebuild_notice=None,
                error=reason,
                nav=build_nav_context(state, request, cfg, profile),
            )
        _auto_rebuild(state, cfg)
        return RedirectResponse(f"/review?msg=dismissed&undo={profile}/{doc_id}", status_code=303)

    @app.post("/trust/{profile}/confirm-row")
    async def trust_confirm_row(profile: str, request: Request):
        import re as _re
        from diagnoser import review

        cfg = _load(state)
        if cfg is None or not cfg.data_root or profile not in [t for t, _ in _profiles(cfg.data_root)]:
            return RedirectResponse("/review", status_code=303)
        form = await request.form()
        doc_id = str(form.get("doc_id") or "")
        if not _re.fullmatch(review.DOC_ID, doc_id):
            return _closed(request, 422, "Not confirmed", "Invalid document id.")
        table = str(form.get("table") or "")
        rk = str(form.get("row_key") or "")
        source = str(form.get("source") or "sample")
        return_to = str(form.get("return_to") or "review")
        try:
            review.confirm_row(cfg.data_root, profile, doc_id, table, rk, cfg.machine_id, source=source)
        except (UserError, OSError) as exc:
            if isinstance(exc, OSError):
                state.log(exc)
            reason = str(exc) if isinstance(exc, UserError) else "a file couldn't be written; try again"
            return _closed(request, 422, "Not confirmed", f"{reason}.")
        _auto_rebuild(state, cfg)
        if return_to == "briefs":
            return RedirectResponse(f"/briefs?profile={profile}&msg=row_confirmed#confirm-brief-rows", status_code=303)
        return RedirectResponse("/review?msg=row_confirmed", status_code=303)

    @app.post("/trust/{profile}/reject-row")
    async def trust_reject_row(profile: str, request: Request):
        import re as _re
        from diagnoser import review, verifylock

        cfg = _load(state)
        if cfg is None or not cfg.data_root or profile not in [t for t, _ in _profiles(cfg.data_root)]:
            return RedirectResponse("/review", status_code=303)
        form = await request.form()
        doc_id = str(form.get("doc_id") or "")
        if not _re.fullmatch(review.DOC_ID, doc_id):
            return _closed(request, 422, "Not saved", "Invalid document id.")
        table = str(form.get("table") or "")
        rk = str(form.get("row_key") or "")
        reason_in = str(form.get("reason") or "")
        return_to = str(form.get("return_to") or "review")
        try:
            event = review.reject_row(cfg.data_root, profile, doc_id, table, rk, cfg.machine_id, reason=reason_in)
        except (UserError, OSError) as exc:
            if "already open" in str(exc):
                return RedirectResponse(f"/review/{profile}/{doc_id}", status_code=303)
            if isinstance(exc, OSError):
                state.log(exc)
            reason = str(exc) if isinstance(exc, UserError) else "a file couldn't be written; try again"
            return _closed(request, 422, "Not saved", f"{reason}.")
        if event["kind"] == "document_reopened":  # a document a person verified: the value is put right there
            verifylock.hold(cfg.data_root, cfg.machine_id)
            return RedirectResponse(f"/review/{profile}/{doc_id}?msg=reopened", status_code=303)
        _auto_rebuild(state, cfg)
        if return_to == "briefs":
            return RedirectResponse(f"/briefs?profile={profile}&msg=row_rejected#confirm-brief-rows", status_code=303)
        return RedirectResponse("/review?msg=row_rejected", status_code=303)

    @app.post("/review/{profile}/{doc_id}/restore")
    async def review_restore(profile: str, doc_id: str, request: Request):
        from diagnoser import not_mine, review

        cfg = _load(state)
        if cfg is None or not cfg.data_root or not _REVIEW_DOC.fullmatch(f"{profile}/{doc_id}"):
            return RedirectResponse("/review", status_code=303)
        counts = False
        try:
            if not_mine.is_away(cfg.data_root, profile, doc_id):
                counts = not_mine.put_back(cfg.data_root, profile, doc_id, cfg.machine_id)
            else:
                review.restore(cfg.data_root, profile, doc_id, cfg.machine_id)
        except (UserError, OSError) as exc:
            if isinstance(exc, OSError):
                state.log(exc)
            reason = str(exc) if isinstance(exc, UserError) else "the staging file couldn't be updated; try again"
            items = review.queue_items(cfg.data_root, auto_read=bool(cfg.auto_read_digital_labs))
            return _render(
                "review_queue.html" if items else "review_done.html",
                422,
                mode=state.mode,
                cfg=cfg,
                items=items,
                progress=review.progress_counts(cfg.data_root, auto_read=bool(cfg.auto_read_digital_labs)),
                message=None,
                rebuild_notice=None,
                error=reason,
                nav=build_nav_context(state, request, cfg, profile),
                dismissed=review.dismissed_items(cfg.data_root),
                undo="",
            )
        _auto_rebuild(state, cfg)
        return RedirectResponse(f"/review/{profile}/{doc_id}{'/rows?msg=put_back' if counts else '?msg=restored'}", status_code=303)

    @app.post("/review/{profile}/{doc_id}/reopen")
    async def review_reopen(profile: str, doc_id: str):
        from diagnoser import review

        cfg = _load(state)
        if cfg is None or not cfg.data_root or not _REVIEW_DOC.fullmatch(f"{profile}/{doc_id}"):
            return RedirectResponse("/review", status_code=303)
        try:
            review.reopen(cfg.data_root, profile, doc_id, cfg.machine_id)
        except UserError as exc:
            if "already open" in str(exc):
                return RedirectResponse(f"/review/{profile}/{doc_id}", status_code=303)
            return RedirectResponse(f"/trends?profile={profile}&msg=noreopen", status_code=303)
        except OSError:
            return RedirectResponse(f"/trends?profile={profile}&msg=noreopen", status_code=303)
        verifylock.hold(cfg.data_root, cfg.machine_id)  # only once the reopen succeeded: a failed one leaves no lock
        return RedirectResponse(f"/review/{profile}/{doc_id}?msg=reopened", status_code=303)

    @app.get("/review/{profile}/{doc_id}/rows")
    async def review_rows(request: Request, profile: str, doc_id: str, msg: str = ""):
        from diagnoser import rowdrop

        cfg = _load(state)
        try:
            model = rowdrop.page_model(cfg.data_root, profile, doc_id, auto_read=bool(cfg.auto_read_digital_labs)) if cfg is not None and cfg.data_root else None
        except UserError:
            model = None
        if model is None:
            return RedirectResponse("/trends", status_code=303)
        return _render(
            "review_rows.html",
            mode=state.mode,
            message=MESSAGES.get(msg),
            error=None,
            nav=build_nav_context(state, request, cfg, profile),
            **model,
        )

    @app.post("/review/{profile}/{doc_id}/rows")
    async def review_rows_save(profile: str, doc_id: str, request: Request):
        from diagnoser import rowdrop

        cfg = _load(state)
        if cfg is None or not cfg.data_root or not _REVIEW_DOC.fullmatch(f"{profile}/{doc_id}"):
            return RedirectResponse("/trends", status_code=303)
        form = {k: v for k, v in (await request.form()).multi_items() if isinstance(v, str)}
        try:
            if not form.get("row_key"):  # a position alone may be another row by now; `act` compares the name
                raise UserError(rowdrop.CHANGED)
            msg = rowdrop.act(cfg.data_root, profile, doc_id, form, cfg.machine_id)
        except (UserError, OSError) as exc:
            # An OSError's text can hold a path, so it gets a fixed message.
            reason = str(exc) if isinstance(exc, UserError) else "the event file couldn't be written; try again"
            try:
                model = rowdrop.page_model(cfg.data_root, profile, doc_id, auto_read=bool(cfg.auto_read_digital_labs))
            except UserError:
                return RedirectResponse("/trends", status_code=303)
            return _render(
                "review_rows.html",
                422,
                mode=state.mode,
                message=None,
                error=reason,
                nav=build_nav_context(state, request, cfg, profile),
                **model,
            )
        # As every other write to a verified document, and only once the drop succeeded: a failed one leaves no lock.
        verifylock.hold(cfg.data_root, cfg.machine_id)
        return RedirectResponse(f"/review/{profile}/{doc_id}/rows?msg={msg}", status_code=303)

    @app.get("/review/{profile}/{doc_id}/crop/{table}/{index}.png")
    async def review_row_crop(profile: str, doc_id: str, table: str, index: int):
        from diagnoser import review

        cfg = _load(state)
        if cfg is None or not cfg.data_root or not _REVIEW_DOC.fullmatch(f"{profile}/{doc_id}") or not (review.is_staged(cfg.data_root, profile, doc_id) or review.verified_path(cfg.data_root, profile, doc_id).is_file()):
            return PlainTextResponse("Not found.", status_code=404)
        try:
            png = review.row_crop_png(cfg, cfg.data_root, profile, doc_id, table, index)
        except UserError as exc:
            return PlainTextResponse(str(exc), status_code=404)
        except Exception as exc:
            state.log(exc)
            return PlainTextResponse("This crop can't be shown: its file couldn't be read.", status_code=404)
        return Response(png, media_type="image/png")

    @app.get("/review/{profile}/{doc_id}/page/{n}.png")
    async def review_page_image(profile: str, doc_id: str, n: int):
        from diagnoser import review

        cfg = _load(state)
        if cfg is None or not cfg.data_root or not _REVIEW_DOC.fullmatch(f"{profile}/{doc_id}") or not (
            review.is_staged(cfg.data_root, profile, doc_id) or review.verified_path(cfg.data_root, profile, doc_id).is_file()
        ):
            return PlainTextResponse("Not found.", status_code=404)
        try:
            png = review.page_png(cfg, doc_id, n)
        except UserError as exc:
            return PlainTextResponse(str(exc), status_code=404)
        except Exception as exc:  # a locked file, or a damaged one: MuPDF's errors derive straight from Exception
            state.log(exc)
            return PlainTextResponse("This page can't be shown: its file couldn't be read.", status_code=404)
        return Response(png, media_type="image/png")

    def _set_view_stale(conn: sqlite3.Connection, profile: str) -> bool:
        """Whether the set view says the cache may be out of date (`set_ranges.stale`): also when the decisions
        can't be read to compare."""
        from diagnoser import set_ranges

        cfg = _load(state)
        if cfg is None or not cfg.data_root:
            return True
        try:
            return set_ranges.stale(conn, cfg.data_root, [profile])
        except (UserError, OSError, ValueError):
            return True

    def _vitals_model(cfg, conn: sqlite3.Connection | None, profile: str, sign: str, typed: dict | None = None) -> dict:
        """The Vital signs section: the charts, the form (with what was `typed` when it was refused) and the typed readings."""
        root = cfg.data_root if cfg is not None else None
        log, problem = home_readings.Log(), ""
        if root:
            try:
                log = home_readings.load(root, profile)
                problem = events.problem(root, profile)
            except OSError:  # the documents' charts still show
                problem = "the event files couldn't be checked"
        return vital_signs.vital_signs(conn, profile, home_readings.rows(log)) | {
            "log": log, "problem": problem, "can_type": bool(root), "sign": home_readings.form_sign(sign),
            "form": typed or {}, "today": date.today().isoformat(), "signs": home_readings.FORM_SIGNS, "arms": home_readings.ARMS,
            "positions": home_readings.POSITIONS, "device_max": home_readings.DEVICE_MAX, "words": vital_signs.SETTING_WORDS}

    def _not_charted_model(cfg, conn: sqlite3.Connection, profile: str) -> dict:
        """The results on no chart, and the codes one press can confirm for them, as the LOINC map page offers them."""
        from diagnoser import normalize, trends

        try:
            suggested = _mappings_model(cfg)["suggested"] if cfg is not None and cfg.data_root else []
            confirmed = normalize.load_map(cfg.data_root) if cfg is not None and cfg.data_root else {}
        except (UserError, OSError, sqlite3.OperationalError):  # the LOINC map page says what is wrong with the map; an older cache lacks a table
            suggested, confirmed = [], {}
        rows = trends.not_charted(conn, profile, suggested, confirmed)
        used = {r["suggestion"]["key"] for r in rows if r["suggestion"]}
        return {"not_charted": rows, "offers": [s for s in suggested if s["key"] in used]}

    def _trends_model(request: Request | None, profile: str, view: str = "printed", sign: str = "", typed: dict | None = None) -> dict:
        from diagnoser import followups, trends
        from diagnoser.serve import missing

        conn = trends.open_cache(state.ctx.cache_db)
        cfg = _load(state)
        if conn is None:  # the typed readings are in the event files, so they show and can be added without a cache
            tokens = [t for t, _ in _profiles(cfg.data_root)] if cfg is not None and cfg.data_root else []
            chosen = _resolve_profile(request, tokens, profile)
            return {"cache": False, "profiles": tokens, "profile": chosen, "vitals": _vitals_model(cfg, None, chosen, sign, typed) if chosen else None}
        view = trends.check_view(view)
        try:
            tokens = trends.profiles(conn)
            chosen = _resolve_profile(request, tokens, profile)
            model = {"tests": [], "timeline": [], "follow_ups": []}
            if chosen:
                closed = followups.closed_in_files(cfg.data_root, chosen, conn) if cfg is not None and cfg.data_root else set()
                fus = trends.open_follow_ups(conn, chosen, closed)
                model = {"tests": trends.tests(conn, chosen), "held_rows": trends.held_rows(conn, chosen), "scans": body_scans.body_scans(conn, chosen), "numbers": test_numbers.test_numbers(conn, chosen), "microbiome": microbiome.microbiome(conn, chosen),
                         "scores": score_charts.score_charts(conn, chosen), "cultures": cultures.dated(conn, chosen),
                         "vitals": _vitals_model(cfg, conn, chosen, sign, typed),
                         "timeline": trends.timeline(conn, chosen), "follow_ups": fus,
                         "missing": missing.section(state, cfg, conn, chosen, fus), **_not_charted_model(cfg, conn, chosen)}
                if view == "set":
                    model |= {"set_stale": _set_view_stale(conn, chosen), "set_count": trends.set_range_count(conn, chosen)}
        finally:
            conn.close()
        return {"cache": True, "profiles": tokens, "profile": chosen, "view": view, "not_charted": [], "offers": [], **model}

    @app.get("/trends")
    async def trends_page(request: Request, profile: str = "", msg: str = "", view: str = "", reading: str = "", undo: str = ""):
        asked = address.find("sign", reading, home_readings.FORM_SIGNS)
        model = _trends_model(request, profile, view, asked.key if asked else "")
        cfg = _load(state)
        saved = model["vitals"]["log"].readings.get(undo) if msg == "reading_saved" and model.get("vitals") else None
        try:
            pregnant = saved is not None and home_readings.in_pregnancy(cfg.data_root, model["profile"], saved)
        except Exception as exc:  # noqa: BLE001 - the reading is saved, so the page still says so
            state.log(exc)
            pregnant = False
        resp = _render(
            "trends.html",
            mode=state.mode,
            message=MESSAGES.get(msg),
            reading_note=home_readings.IN_PREGNANCY if pregnant else "",
            rebuild_notice=state.pop_rebuild_notice(),
            error=None,
            nav=build_nav_context(state, request, cfg, model.get("profile", "")),
            undo_reading=undo if msg in ("reading_saved", "reading_removed") and _EVENT_ID_RE.fullmatch(undo) else "",
            undo_restores=msg == "reading_removed",
            **model,
        )
        if profile and profile in model.get("profiles", []):
            _set_profile_cookie(resp, profile)
        return resp

    @app.post("/trends/{profile}/reading")
    async def reading_save(profile: str, request: Request):
        """A home reading typed on the page: save it, remove it, or bring it back."""
        from diagnoser import trends

        cfg = _load(state)
        if cfg is None or not cfg.data_root or profile not in [t for t, _ in _profiles(cfg.data_root)]:
            return RedirectResponse("/trends", status_code=303)
        form: dict = {k: v for k, v in (await request.form()).multi_items() if isinstance(v, str)}
        view, sign = trends.check_view(request.query_params.get("view")), home_readings.form_sign(form.get("sign")).key
        try:
            msg, reading_id = home_readings.act(cfg.data_root, profile, form, cfg.machine_id)
        except (UserError, OSError) as exc:
            # An OSError's text can hold a path, so it gets a fixed message.
            reason = str(exc) if isinstance(exc, UserError) else "the event file couldn't be written; try again"
            model = _trends_model(request, profile, view, sign, form if form.get("action") == "save" else None)
            return _render("trends.html", 422, mode=state.mode, message=None, error=reason, copies=getattr(exc, "copies", 0),
                           asked=form.get("reading_id") if form.get("action") == "restore" else None,
                           nav=build_nav_context(state, request, cfg, model.get("profile", profile)), **model)
        _auto_rebuild(state, cfg)
        undo = f"&undo={reading_id}" if msg != "reading_restored" else ""
        return RedirectResponse(f"/trends?profile={profile}&reading={address.code('sign', sign)}&msg={msg}{undo}{_kept_view('/trends', view)}", status_code=303)

    @app.get("/trends/{profile}/vital/{key}.html")
    async def vital_chart(request: Request, profile: str, key: str):
        """One vital sign in one setting: home, clinic and not stated are three charts."""
        from diagnoser import trends

        cfg = _load(state)
        if not (_PROFILE_RE.fullmatch(profile) and re.fullmatch(address.PATTERN, key)):
            return PlainTextResponse("Not found.", status_code=404)
        typed = home_readings.rows(home_readings.load(cfg.data_root, profile)) if cfg is not None and cfg.data_root else []
        conn = trends.open_cache(state.ctx.cache_db)
        try:
            chart = address.find("vital", key, vital_signs.vital_signs(conn, profile, typed)["charts"])
        finally:
            if conn is not None:
                conn.close()
        if chart is None:
            return PlainTextResponse("Not found.", status_code=404)
        try:
            html = trends.page_html(vital_signs.figure(chart), theme=_theme(request), text=_text_size(request), panels=1)
            csp = trends.chart_csp(html)
        except ValueError:  # as in `trend_chart`: refused, with the page's own strict policy
            return PlainTextResponse("This chart can't be shown: it didn't pass the page's script check.", status_code=422)
        return HTMLResponse(html, headers={"Content-Security-Policy": csp})

    @app.post("/trends/{profile}/follow-up")
    async def follow_up_close(profile: str, request: Request):
        from diagnoser import followups, trends

        cfg = _load(state)
        conn = trends.open_cache(state.ctx.cache_db)
        if cfg is None or not cfg.data_root or conn is None or not _PROFILE_RE.fullmatch(profile):
            if conn is not None:
                conn.close()
            return RedirectResponse("/trends", status_code=303)
        form = {k: v for k, v in (await request.form()).multi_items() if isinstance(v, str)}
        view = trends.check_view(request.query_params.get("view"))
        try:
            if profile not in trends.profiles(conn):
                return RedirectResponse("/trends", status_code=303)
            followups.close(cfg.data_root, conn, profile, form, cfg.machine_id)
        except (UserError, OSError) as exc:
            # An OSError's text can hold a path, so it gets a fixed message.
            reason = str(exc) if isinstance(exc, UserError) else "the event file couldn't be written; try again"
            conn.close()
            model = _trends_model(request, profile, view)
            return _render(
                "trends.html",
                422,
                mode=state.mode,
                message=None,
                error=reason,
                nav=build_nav_context(state, request, cfg, model.get("profile", profile)),
                **model,
            )
        finally:
            conn.close()
        return RedirectResponse(f"/trends?profile={profile}&msg=fu_closed{_kept_view('/trends', view)}#follow-ups", status_code=303)

    @app.get("/trends/{profile}/scan/{key}.html")
    async def scan_chart(request: Request, profile: str, key: str):
        """One body scan measure at one site: a series per method, never joined."""
        from diagnoser import trends

        if not (_PROFILE_RE.fullmatch(profile) and re.fullmatch(address.PATTERN, key)):
            return PlainTextResponse("Not found.", status_code=404)
        conn = trends.open_cache(state.ctx.cache_db)
        if conn is None:
            return PlainTextResponse("Not found.", status_code=404)
        try:
            chart = address.find("scan", key, body_scans.body_scans(conn, profile)["charts"])
        finally:
            conn.close()
        if chart is None:
            return PlainTextResponse("Not found.", status_code=404)
        try:
            html = trends.page_html(body_scans.figure(chart), theme=_theme(request), text=_text_size(request), panels=1)
            csp = trends.chart_csp(html)
        except ValueError:  # as in `trend_chart`: refused, with the page's own strict policy
            return PlainTextResponse("This chart can't be shown: it didn't pass the page's script check.", status_code=422)
        return HTMLResponse(html, headers={"Content-Security-Policy": csp})

    @app.get("/trends/{profile}/test/{key}.html")
    async def test_chart(request: Request, profile: str, key: str):
        """One number of a test that isn't a lab's (`measurements.TESTS`): a series per method, never joined."""
        from diagnoser import trends

        if not (_PROFILE_RE.fullmatch(profile) and re.fullmatch(test_numbers.CHART_PATTERN, key)):
            return PlainTextResponse("Not found.", status_code=404)
        conn = trends.open_cache(state.ctx.cache_db)
        if conn is None:
            return PlainTextResponse("Not found.", status_code=404)
        try:
            chart = test_numbers.find(conn, profile, key)
        finally:
            conn.close()
        if chart is None:
            return PlainTextResponse("Not found.", status_code=404)
        try:
            html = trends.page_html(test_numbers.figure(chart), theme=_theme(request), text=_text_size(request), panels=1)
            csp = trends.chart_csp(html)
        except ValueError:  # as in `trend_chart`: refused, with the page's own strict policy
            return PlainTextResponse("This chart can't be shown: it didn't pass the page's script check.", status_code=422)
        return HTMLResponse(html, headers={"Content-Security-Policy": csp})

    @app.get("/trends/{profile}/score/{key}.html")
    async def score_chart(request: Request, profile: str, key: str):
        """One questionnaire's printed scores out of one maximum."""
        from diagnoser import trends

        if not (_PROFILE_RE.fullmatch(profile) and re.fullmatch(score_charts.CHART_PATTERN, key)):
            return PlainTextResponse("Not found.", status_code=404)
        conn = trends.open_cache(state.ctx.cache_db)
        if conn is None:
            return PlainTextResponse("Not found.", status_code=404)
        try:
            chart = score_charts.find(conn, profile, key)
        finally:
            conn.close()
        if chart is None:
            return PlainTextResponse("Not found.", status_code=404)
        try:
            html = trends.page_html(score_charts.figure(chart), theme=_theme(request), text=_text_size(request), panels=1)
            csp = trends.chart_csp(html)
        except ValueError:  # as in `trend_chart`: refused, with the page's own strict policy
            return PlainTextResponse("This chart can't be shown: it didn't pass the page's script check.", status_code=422)
        return HTMLResponse(html, headers={"Content-Security-Policy": csp})

    @app.get("/trends/reports")
    async def microbiome_page(request: Request, profile: str = ""):
        """The gut microbiome reports on a page of their own: one can hold hundreds of values."""
        from diagnoser import trends

        cfg = _load(state)
        conn = trends.open_cache(state.ctx.cache_db)
        chosen, model = "", {"reports": [], "trends": []}
        if conn is not None:
            try:
                chosen = _resolve_profile(request, trends.profiles(conn), profile)
                if chosen:
                    model = microbiome.microbiome(conn, chosen)
            finally:
                conn.close()
        resp = _render("microbiome.html", mode=state.mode, cache=conn is not None, profile=chosen,
                       nav=build_nav_context(state, request, cfg, chosen), **model)
        if profile and profile == chosen:
            _set_profile_cookie(resp, profile)
        return resp

    @app.get("/trends/{profile}/report/{key}.html")
    async def microbiome_chart(request: Request, profile: str, key: str):
        """One microbiome measure from one lab and method: another lab's numbers are never on it."""
        from diagnoser import trends

        if not (_PROFILE_RE.fullmatch(profile) and re.fullmatch(microbiome.CHART_PATTERN, key)):
            return PlainTextResponse("Not found.", status_code=404)
        conn = trends.open_cache(state.ctx.cache_db)
        if conn is None:
            return PlainTextResponse("Not found.", status_code=404)
        try:
            trend = microbiome.find(conn, profile, key)
        finally:
            conn.close()
        if trend is None:
            return PlainTextResponse("Not found.", status_code=404)
        try:
            html = trends.page_html(microbiome.figure(trend), theme=_theme(request), text=_text_size(request), panels=1,
                                    header_html=trends.notes_header(microbiome.chart_notes(trend)))
            csp = trends.chart_csp(html)
        except ValueError:  # as in `trend_chart`: refused, with the page's own strict policy
            return PlainTextResponse("This chart can't be shown: it didn't pass the page's script check.", status_code=422)
        return HTMLResponse(html, headers={"Content-Security-Policy": csp})

    @app.get("/trends/{profile}/{key}.html")
    async def trend_chart(request: Request, profile: str, key: str, view: str = ""):
        """One test's chart. `view=set` draws the owner's set range, with a switch and the stale banner above it;
        any other `view` is the printed view, the page exactly as it was before the set view existed."""
        from diagnoser import trends

        if not (_PROFILE_RE.fullmatch(profile) and re.fullmatch(address.PATTERN, key)):
            return PlainTextResponse("Not found.", status_code=404)
        view = trends.check_view(view)
        conn = trends.open_cache(state.ctx.cache_db)
        if conn is None:
            return PlainTextResponse("Not found.", status_code=404)
        header = ""
        try:
            loinc = trends.by_address(conn, key)
            rows = trends.series(conn, profile, loinc, view) if loinc else []
            days = [r["day"] for r in rows]
            periods = trends.med_periods(conn, profile, min(days), max(days)) if rows else []
            if rows and view == "set":
                header = trends.view_header(profile, loinc, view, stale=_set_view_stale(conn, profile))
        finally:
            conn.close()
        if not rows:
            return PlainTextResponse("Not found.", status_code=404)
        try:
            html = trends.chart_html(loinc, rows, periods, theme=_theme(request), text=_text_size(request), view=view, header_html=header)
            csp = trends.chart_csp(html)
        except ValueError:
            # The chart failed its script check (trends.script_hashes): refuse it, with the page's own strict policy.
            return PlainTextResponse("This chart can't be shown: it didn't pass the page's script check.", status_code=422)
        return HTMLResponse(html, headers={"Content-Security-Policy": csp})

    def _duplicates_model(request: Request | None, profile: str) -> dict:
        from diagnoser import dedup, trends

        conn = trends.open_cache(state.ctx.cache_db)
        if conn is None:
            return {"cache": False}
        try:
            tokens = trends.profiles(conn)
            chosen = _resolve_profile(request, tokens, profile)
            model = dedup.page_model(conn, chosen) if chosen else {"groups": [], "near": []}
        finally:
            conn.close()
        return {"cache": True, "profiles": tokens, "profile": chosen, **model}

    @app.get("/duplicates")
    async def duplicates_page(request: Request, profile: str = "", msg: str = ""):
        model = _duplicates_model(request, profile)
        cfg = _load(state)
        resp = _render(
            "duplicates.html",
            mode=state.mode,
            message=MESSAGES.get(msg),
            error=None,
            nav=build_nav_context(state, request, cfg, model.get("profile", "")),
            **model,
        )
        if profile and profile in model.get("profiles", []):
            _set_profile_cookie(resp, profile)
        return resp

    @app.post("/duplicates/{profile}")
    async def duplicates_save(profile: str, request: Request):
        from diagnoser import dedup, trends

        cfg = _load(state)
        conn = trends.open_cache(state.ctx.cache_db)
        if cfg is None or not cfg.data_root or conn is None or not _PROFILE_RE.fullmatch(profile):
            if conn is not None:
                conn.close()
            return RedirectResponse("/duplicates", status_code=303)
        form = await request.form()
        others = [v for v in form.getlist("b") if isinstance(v, str)]
        try:
            if profile not in trends.profiles(conn):
                return RedirectResponse("/duplicates", status_code=303)
            dedup.override(cfg.data_root, conn, profile, str(form.get("decision") or ""), str(form.get("a") or ""), others, cfg.machine_id)
        except (UserError, OSError) as exc:
            # An OSError's text can hold a path, so it gets a fixed message.
            reason = str(exc) if isinstance(exc, UserError) else "the event file couldn't be written; try again"
            model = _duplicates_model(request, profile)
            return _render(
                "duplicates.html",
                422,
                mode=state.mode,
                message=None,
                error=reason,
                nav=build_nav_context(state, request, cfg, model.get("profile", profile)),
                **model,
            )
        finally:
            conn.close()
        return RedirectResponse(f"/duplicates?profile={profile}&msg=dedup", status_code=303)
    def _mappings_model(cfg):
        from diagnoser import mappings, trends

        conn = trends.open_cache(state.ctx.cache_db)
        if conn is not None:
            conn.row_factory = None
        try:
            return mappings.page_model(cfg.data_root, conn)
        finally:
            if conn is not None:
                conn.close()

    def _sources_model(cfg) -> dict:
        from diagnoser import biometrics, sources, trends, wearables

        root = cfg.data_root
        proposals = []
        for p in sources.pending_proposals(root):
            try:
                daily = wearables.preview(root, sources._tables_from_data(p["profile"], p["source"], p["spec"]))
            except UserError as exc:
                daily = {"error": str(exc)}
            proposals.append(p | {"preview": sources.preview_proposal(cfg, p["profile"], p["source"], p["spec"]), "daily": daily})
        picks = []
        conn = trends.open_cache(state.ctx.cache_db)
        try:
            for token in trends.profiles(conn) if conn is not None else []:
                picks.extend({"profile": token} | m for m in biometrics.sources_by_metric(conn, token))
        finally:
            if conn is not None:
                conn.close()
        return {
            "proposals": proposals,
            "confirmed": sources.load_all_tables(root),
            "inbox_labs": sources.inbox_lab_tables(root),
            "wearable_inbox": wearables.inbox_status(root),
            "picks": picks,
        }

    def _sources_render(request: Request, cfg, status: int = 200, message=None, error=None):
        return _render(
            "sources.html",
            status,
            mode=state.mode,
            message=message,
            error=error,
            model=_sources_model(cfg) if cfg is not None and cfg.data_root else None,
            rebuild_notice=state.pop_rebuild_notice(),
            nav=build_nav_context(state, request, cfg),
        )

    @app.get("/sources")
    async def sources_page(request: Request, msg: str = ""):
        return _sources_render(request, _load(state), message=MESSAGES.get(msg))

    @app.post("/sources")
    async def sources_save(request: Request):
        from diagnoser import sources

        cfg = _load(state)
        if cfg is None or not cfg.data_root:
            return RedirectResponse("/sources", status_code=303)
        form = await request.form()
        profile, source, action = (str(form.get(k) or "") for k in ("profile", "source", "action"))
        try:
            res = sources.confirm_proposal(cfg.data_root, profile, source, action, cfg.machine_id)
            return RedirectResponse(f"/sources?msg=source_{res}", status_code=303)
        except (UserError, OSError) as exc:
            reason = str(exc) if isinstance(exc, UserError) else "a file couldn't be written; try again"
            return _sources_render(request, cfg, 422, error=reason)

    @app.post("/sources/assign")
    async def sources_assign(request: Request):
        from diagnoser import wearables

        cfg = _load(state)
        if cfg is None or not cfg.data_root:
            return RedirectResponse("/sources", status_code=303)
        form = await request.form()
        sha, choice = (str(form.get(k) or "") for k in ("file", "choice"))
        try:
            res = wearables.assign(cfg.data_root, sha, choice)
        except (UserError, OSError) as exc:
            reason = str(exc) if isinstance(exc, UserError) else "a file couldn't be read or written; try again"
            return _sources_render(request, cfg, 422, error=reason)
        return RedirectResponse(f"/sources?msg=wearable_{res}#wearable-inbox", status_code=303)

    def _held_sources(profile: str, metric: str) -> set[str]:
        from diagnoser import biometrics, trends

        conn = trends.open_cache(state.ctx.cache_db)
        if conn is None:
            return set()
        try:
            return {s for m in biometrics.sources_by_metric(conn, profile) if m["metric"] == metric for s in m["sources"]}
        finally:
            conn.close()

    @app.post("/sources/pick")
    async def sources_pick(request: Request):
        from diagnoser import biometrics

        cfg = _load(state)
        if cfg is None or not cfg.data_root:
            return RedirectResponse("/sources", status_code=303)
        form = await request.form()
        profile, metric, source = (str(form.get(k) or "") for k in ("profile", "metric", "source"))
        try:
            if source and source not in _held_sources(profile, metric):
                raise UserError("that source holds no values for this metric (as of the last rebuild)")
            biometrics.pick(cfg.data_root, profile, metric, source, cfg.machine_id)
        except (UserError, OSError) as exc:
            reason = str(exc) if isinstance(exc, UserError) else "a file couldn't be written; try again"
            return _sources_render(request, cfg, 422, error=reason)
        _auto_rebuild(state, cfg)
        return RedirectResponse("/sources?msg=source_picked#picks", status_code=303)

    @app.get("/mappings")
    async def mappings_page(request: Request, msg: str = ""):
        cfg = _load(state)
        model = _mappings_model(cfg) if cfg is not None and cfg.data_root else None
        return _render(
            "mappings.html",
            mode=state.mode,
            message=MESSAGES.get(msg),
            error=None,
            model=model,
            rebuild_notice=state.pop_rebuild_notice(),
            nav=build_nav_context(state, request, cfg),
        )

    @app.post("/mappings")
    async def mappings_save(request: Request):
        from diagnoser import mappings

        cfg = _load(state)
        if cfg is None or not cfg.data_root:
            return RedirectResponse("/mappings", status_code=303)
        form = await request.form()
        key, code, action = (str(form.get(k) or "") for k in ("key", "loinc", "action"))
        try:
            if action == "confirm":
                mappings.confirm(cfg.data_root, key, code, mappings.listed(_mappings_model(cfg)))
                # A warning only: the entry is saved either way, and the page names the rows. A failure to read
                # the cache here mustn't report the saved entry as not saved.
                try:
                    warned = bool(mappings.warnings(_mappings_model(cfg), key))
                except (UserError, OSError, sqlite3.Error):
                    warned = False
                return RedirectResponse("/mappings?msg=mapped_warn#confirmed" if warned else "/mappings?msg=mapped", status_code=303)
            if action == "confirm_suggested":
                picks = [v for v in form.getlist("pick") if isinstance(v, str)]
                whole = mappings.accept_suggested(cfg.data_root, picks, _mappings_model(cfg))
                _auto_rebuild(state, cfg)
                if then := chart_offer.then(str(form.get("then") or "")):  # asked right after Verify
                    said = "".join(f"&{k}={v}" for k in ("ruled", "marks") if (v := _undo_doc(str(form.get(k) or ""))))  # that page's other notes on the paper
                    return RedirectResponse(f"{then}?msg={'charted_all' if whole else 'charted_rest'}{said}", status_code=303)
                back = str(form.get("back") or "")  # pressed on Trends, for this person
                if back in [t for t, _ in _profiles(cfg.data_root)]:
                    return RedirectResponse(f"/trends?profile={back}&msg={'charted_all' if whole else 'charted_some'}{_kept_view('/trends', str(form.get('view') or ''))}#tests", status_code=303)
                return RedirectResponse(f"/mappings?msg={'mapped_all' if whole else 'mapped_some'}", status_code=303)
            if action == "remove":
                done = mappings.remove(cfg.data_root, key, str(form.get("saved") or ""), cfg.machine_id)
                return RedirectResponse(f"/mappings?msg={'unmapped' if done else 'unchanged'}#confirmed", status_code=303)
            if action == "reject":
                done = mappings.reject(cfg.data_root, key, cfg.machine_id)
                return RedirectResponse(f"/mappings?msg={'rejected' if done else 'unchanged'}", status_code=303)
            if action == "undo_auto":
                done = mappings.undo_auto(cfg.data_root, key, code, cfg.machine_id)
                return RedirectResponse(f"/mappings?msg={'auto_undone' if done else 'unchanged'}", status_code=303)
        except (UserError, OSError) as exc:
            # An OSError's text can hold a path, so it gets a fixed message.
            reason = str(exc) if isinstance(exc, UserError) else "a file couldn't be written; try again"
            return _render(
                "mappings.html",
                422,
                mode=state.mode,
                message=None,
                error=reason,
                model=_mappings_model(cfg),
                nav=build_nav_context(state, request, cfg),
            )
        return RedirectResponse("/mappings", status_code=303)

    def _medications_model(request: Request | None, cfg, profile: str) -> dict:
        from diagnoser import medications, rxnorm, scrub

        tokens = [t for t, _ in _profiles(cfg.data_root if cfg else None)]
        chosen = _resolve_profile(request, tokens, profile)
        model: dict = {}
        if chosen:
            try:
                model = medications.page_model(cfg.data_root, chosen, cache_db=state.ctx.cache_db)
                model["papers_said"] = [] if model["papers"] else medications.papers_said(cfg, chosen, state.ctx.cache_db)
            except (UserError, OSError) as exc:
                state.log(exc)
                model = {"unread": True}
        names_waiting, kept_back = 0, 0  # to look up, and never sent: Setup's button can't clear those
        if chosen:
            try:
                pending = rxnorm.pending_names(cfg.data_root, chosen)
                names_waiting = len(pending)
                names_waiting = len(scrub.sendable(cfg.data_root, pending))
                kept_back = len(pending) - names_waiting
            except (UserError, OSError):
                pass
        return {"profiles": tokens, "profile": chosen, "names_waiting": names_waiting,
                "names_not_sent": scrub.not_sent(kept_back) if kept_back else "",
                "auto_lookup_med_names": bool(cfg.auto_lookup_med_names), **model}

    @app.get("/medications")
    async def medications_page(request: Request, profile: str = "", msg: str = "", undo: str = ""):
        cfg = _load(state)
        if cfg is None or not cfg.data_root:
            return RedirectResponse("/", status_code=303)
        model = _medications_model(request, cfg, profile)
        resp = _render(
            "medications.html",
            headers={"Content-Security-Policy": SCRIPT_CSP},
            mode=state.mode,
            message=MESSAGES.get(msg),
            undo_id=undo if msg == "med_stopped" and undo in model.get("undo_stops", {}) else "",
            rebuild_notice=state.pop_rebuild_notice(),
            error=None,
            enhance_sri=_enhance_integrity(),
            nav=build_nav_context(state, request, cfg, model.get("profile", "")),
            **model,
        )
        if profile and profile in model.get("profiles", []):
            _set_profile_cookie(resp, profile)
        return resp

    def _maybe_start_bg_med_lookup(state: ServeState, cfg: MachineConfig) -> threading.Thread | None:
        """Start an opt-in background medication name lookup after save, keeping demo-mode refusal and encryption gate."""
        from diagnoser import rebuild, rxnorm, setup_page
        from diagnoser.scrub import sendable

        if not cfg.auto_lookup_med_names:
            return None
        if getattr(state, "mode", "real") == "fixtures":
            return None
        not_looked_up = "Medication names weren't looked up automatically"

        def _say(what: str, why: Exception | str) -> None:
            """The next page that loads says why: nobody is waiting on this lookup to hear it otherwise. An exception's
            text is redacted; anything but a refusal gets a fixed reason, since its text can hold a path."""
            reason = why if isinstance(why, str) else setup_page.redact_message(state.ctx, cfg, str(why))
            state.add_rebuild_notice("warn", f"{what} ({reason}).")

        def _failed(n: int) -> None:
            _say("Medication names weren't all looked up automatically",
                 f"{n} lookup(s) failed; check the internet connection, then use Look up medication names on Setup")

        try:
            gates.check_encryption(state.ctx, cfg, what="Look up medication names")
        except GateRefused as exc:
            _say(not_looked_up, exc)
            return None
        try:
            if not sendable(cfg.data_root, rxnorm.pending_names(cfg.data_root)):  # one that is never sent would start this at every save
                return None
        except UserError as exc:
            _say(not_looked_up, exc)
            return None
        except OSError as exc:
            state.log(exc)
            _say(not_looked_up, "a file couldn't be read")
            return None
        if not state.run_lock.acquire(blocking=False):
            return None

        def _worker() -> None:
            what = not_looked_up
            try:
                setup_page.run_refs_action(state, cfg, on_failed=_failed)
                what = "Medication names were looked up, but the database wasn't refreshed"
                gates.check_encryption(state.ctx, cfg, what="Update database")
                rebuild.run_rebuild(state.ctx, cfg)
            except (GateRefused, UserError) as exc:
                _say(what, exc)
            except Exception as exc:
                state.log(exc)
                _say(what, "something went wrong")
            finally:
                state.run_lock.release()

        thread = threading.Thread(target=_worker, name="diagnoser-bg-refs", daemon=True)
        try:
            thread.start()
        except Exception:
            state.run_lock.release()
            return None
        state.bg_refs_thread = thread
        return thread

    @app.post("/medications/{profile}/auto-lookup")
    async def medications_auto_lookup(profile: str, request: Request):
        cfg = _load(state)
        if cfg is None or not cfg.data_root or profile not in [t for t, _ in _profiles(cfg.data_root)]:
            return RedirectResponse("/medications", status_code=303)
        raw = await request.form()
        cfg.auto_lookup_med_names = raw.get("auto_lookup_names") == "on"
        state.ctx.save(cfg)
        msg = "auto_lookup_on" if cfg.auto_lookup_med_names else "auto_lookup_off"
        return RedirectResponse(f"/medications?profile={profile}&msg={msg}", status_code=303)

    @app.post("/medications/{profile}")
    async def medications_save(profile: str, request: Request):
        from diagnoser import medications

        cfg = _load(state)
        if cfg is None or not cfg.data_root or profile not in [t for t, _ in _profiles(cfg.data_root)]:
            return RedirectResponse("/medications", status_code=303)
        raw = await request.form()
        form: dict = {k: v for k, v in raw.items() if isinstance(v, str)}
        for many in ("items", "shown"):
            form[many] = [v for v in raw.getlist(many) if isinstance(v, str)]
        try:
            if form.get("action") == "rename" and form.get("which") == "wrong" and form.get("confirmed") != "yes":
                # the wrong medicine entered: the old and new name side by side, and what changes, before anything is saved
                log = medications.load(cfg.data_root, profile)
                item_id = str(form.get("item_id") or "")
                if item_id not in log.items:
                    raise UserError("that item isn't on this profile's log")
                name = medications._new_name(cfg.data_root, profile, form, log, log.items[item_id])
                return _render("medication_rename.html", headers={"Content-Security-Policy": SCRIPT_CSP}, mode=state.mode,
                               nav=build_nav_context(state, request, cfg, profile), profile=profile,
                               check=medications.rename_check(cfg.data_root, profile, item_id, name))
            msg = medications.act(cfg.data_root, profile, form, cfg.machine_id, cache_db=state.ctx.cache_db)
        except (UserError, OSError) as exc:
            # An OSError's text can hold a path, so it gets a fixed message.
            reason = str(exc) if isinstance(exc, UserError) else "the event file couldn't be written; try again"
            model = _medications_model(request, cfg, profile)
            if model.get("unread") and form.get("return_to") == "home":  # back to where it was sent from, which says so too
                state.set_home_notice("fail", f"Not saved: {reason}.", "dash-medications")
                return RedirectResponse(f"/?profile={profile}#dash-medications", status_code=303)
            if form.get("action") == "add":  # keep what was typed: it isn't saved anywhere yet
                model["typed"] = medications.shown_again(cfg.data_root, form)
            resp = _render(
                "medications.html",
                422,
                headers={"Content-Security-Policy": SCRIPT_CSP},
                mode=state.mode,
                message=None,
                error=reason,
                error_prefix=paper_meds.error_prefix(exc),
                enhance_sri=_enhance_integrity(),
                nav=build_nav_context(state, request, cfg, model.get("profile", profile)),
                **model,
            )
            # A refused confirmation shows the list as it is now, to be read again; the add form is filled in by its template.
            # "Leave my list as it is" for several papers has nothing typed to keep.
            sent = {} if form.get("action") in ("confirm", "papers_leave") else form
            return _refilled(resp, cfg.data_root, f"/medications/{profile}", sent, fill=form.get("action") != "add")
        _refresh_form(state, cfg)
        _auto_rebuild(state, cfg)
        if form.get("action") in ("add", "rename", "undo_rename", "reconcile_confirm"):
            _maybe_start_bg_med_lookup(state, cfg)
        if form.get("return_to") == "home":
            return RedirectResponse(f"/?profile={profile}&msg={msg}#dash-medications", status_code=303)
        undo = f"&undo={medications.last_stop(cfg.data_root, profile, str(form.get('item_id')))}" if msg == "med_stopped" else ""
        return RedirectResponse(f"/medications?profile={profile}&msg={msg}{undo}", status_code=303)

    def _issues_model(request: Request | None, cfg, profile: str) -> dict:
        from diagnoser import diaries as diary_log
        from diagnoser import issues

        tokens = [t for t, _ in _profiles(cfg.data_root if cfg else None)]
        chosen = _resolve_profile(request, tokens, profile)
        model = issues.page_model(cfg.data_root, chosen, cache_db=state.ctx.cache_db) if chosen else {}
        kept = diary_log.load(cfg.data_root, chosen) if chosen else None
        return {"profiles": tokens, "profile": chosen, "diaries_of": lambda issue_id: list(diary_log.linked(kept, issue_id)) if kept else [], **model}

    @app.get("/issues")
    async def issues_page(request: Request, profile: str = "", msg: str = "", undo: str = ""):
        cfg = _load(state)
        if cfg is None or not cfg.data_root:
            return RedirectResponse("/", status_code=303)
        model = _issues_model(request, cfg, profile)
        if msg == "checkin_logged" and not _has_checkin(cfg.data_root, model["profile"], undo):
            msg = ""  # undone since, or another person's: as on Home, nothing is said to be saved
        undo_checkin = undo if msg in ("checkin_logged", "checkin_removed") and _EVENT_ID_RE.fullmatch(undo or "") else ""
        resp = _render(
            "issues.html",
            headers={"Content-Security-Policy": SCRIPT_CSP},
            mode=state.mode,
            message=MESSAGES.get(msg),
            rebuild_notice=state.pop_rebuild_notice(),
            error=None,
            enhance_sri=_enhance_integrity(),
            nav=build_nav_context(state, request, cfg, model.get("profile", "")),
            undo_checkin=undo_checkin,
            undo_restores=msg == "checkin_removed",
            **model,
        )
        if profile and profile in model.get("profiles", []):
            _set_profile_cookie(resp, profile)
        return resp

    @app.post("/issues/{profile}")
    async def issues_save(profile: str, request: Request):
        from diagnoser import issues

        cfg = _load(state)
        if cfg is None or not cfg.data_root or profile not in [t for t, _ in _profiles(cfg.data_root)]:
            return RedirectResponse("/issues", status_code=303)
        raw = await request.form()
        form: dict = {k: v for k, v in raw.items() if isinstance(v, str)}
        form["tests"] = [v for v in raw.getlist("tests") if isinstance(v, str)]  # a lab pick's ticks
        written: list[dict] = []
        try:
            msg = issues.act(cfg.data_root, profile, form, cfg.machine_id, written, cache_db=state.ctx.cache_db)
        except (UserError, OSError) as exc:
            # An OSError's text can hold a path, so it gets a fixed message.
            reason = str(exc) if isinstance(exc, UserError) else "the event file couldn't be written; try again"
            model = _issues_model(request, cfg, profile)
            resp = _render(
                "issues.html",
                422,
                headers={"Content-Security-Policy": SCRIPT_CSP},
                mode=state.mode,
                message=None,
                error=reason,
                enhance_sri=_enhance_integrity(),
                nav=build_nav_context(state, request, cfg, model.get("profile", profile)),
                from_paper=form if form.get("action") == "create" and form.get("symptom_doc") else None,
                **model,
            )
            return _refilled(resp, cfg.data_root, f"/issues/{profile}", form)
        if msg != "unchanged":
            _auto_rebuild(state, cfg)
        if msg == "checkin_logged" and written:
            undo = f"&undo={written[0]['id']}"
        elif msg == "checkin_removed" and written:
            undo = f"&undo={written[0]['checkin_id']}"
        else:
            undo = ""
        return RedirectResponse(f"/issues?profile={profile}&msg={msg}{undo}", status_code=303)

    def _phone_model(request: Request | None, cfg, profile: str) -> dict:
        from diagnoser import phone_queue

        tokens = [t for t, _ in _profiles(cfg.data_root)]
        chosen = _resolve_profile(request, tokens, profile)
        return {"profiles": tokens, "profile": chosen, **(phone_queue.page_model(cfg.data_root, chosen, state.ctx.cache_db) if chosen else {})}

    @app.get("/phone")
    async def phone_page(request: Request, profile: str = "", msg: str = ""):
        cfg = _load(state)
        if cfg is None or not cfg.data_root:
            return RedirectResponse("/", status_code=303)
        model = _phone_model(request, cfg, profile)
        resp = _render(
            "phone.html",
            mode=state.mode,
            message=MESSAGES.get(msg),
            error=None,
            nav=build_nav_context(state, request, cfg, model.get("profile", "")),
            **model,
        )
        if profile and profile in model.get("profiles", []):
            _set_profile_cookie(resp, profile)
        return resp

    @app.post("/phone/{profile}")
    async def phone_save(profile: str, request: Request):
        from diagnoser import phone_queue

        cfg = _load(state)
        if cfg is None or not cfg.data_root or profile not in [t for t, _ in _profiles(cfg.data_root)]:
            return RedirectResponse("/phone", status_code=303)
        form = {k: v for k, v in (await request.form()).items() if isinstance(v, str)}
        try:
            msg = phone_queue.act(cfg.data_root, profile, form, cfg.machine_id)
        except (UserError, OSError) as exc:
            # An OSError's text can hold a path, so it gets a fixed message.
            reason = str(exc) if isinstance(exc, UserError) else "a file couldn't be written; try again"
            model = _phone_model(request, cfg, profile)
            return _render(
                "phone.html",
                422,
                mode=state.mode,
                message=None,
                error=reason,
                nav=build_nav_context(state, request, cfg, model.get("profile", profile)),
                typed=form,
                **model,
            )
        _refresh_form(state, cfg)
        if msg == "phone_note_logged":  # a check-in like the Issues page's, so the database follows it too
            _auto_rebuild(state, cfg)
        return RedirectResponse(f"/phone?profile={profile}&msg={msg}", status_code=303)

    from diagnoser.serve.backup_page import backup_router
    from diagnoser.serve.setup import setup_router
    from diagnoser.serve.card import card_router
    from diagnoser.serve.share import share_router

    app.include_router(setup_router(state, _render, _load, MESSAGES))
    app.include_router(backup_router(state, _render, _load))
    app.include_router(share_router(state, _render, _load))
    app.include_router(card_router(state, _render, _load))

    from diagnoser.serve import briefs, diaries, genome, missing, panels, possibilities, ranges, results, safety, search, sent, spotcheck, timelines, whose

    app.include_router(briefs.router(state))
    app.include_router(possibilities.router(state))
    app.include_router(spotcheck.router(state))
    app.include_router(paper_meds.router(state, _maybe_start_bg_med_lookup))
    app.include_router(dx_page.router(state))
    app.include_router(marks_page.router(state))
    app.include_router(results.router(state))
    app.include_router(timelines.router(state))
    app.include_router(diaries.router(state))
    app.include_router(genome.router(state))
    app.include_router(_tour.router(state))
    app.include_router(ranges.router(state))
    app.include_router(panels.router(state))
    app.include_router(missing.router(state, _trends_model))
    app.include_router(upkeep.router(state))
    app.include_router(safety.router(state))
    app.include_router(search.router(state))
    app.include_router(whose.router(state))
    app.include_router(sent.router(state, _render, _load, build_nav_context))

    @app.get("/static/plotly-{digest}.min.js")
    async def plotly_js(digest: str):
        from diagnoser import trends

        body, path, _ = trends.plotly_js()
        if path != f"/static/plotly-{digest}.min.js":
            return PlainTextResponse("Not found.", status_code=404)
        return Response(body, media_type="text/javascript")

    @app.get("/static/app.css")
    async def css():
        return Response((HERE / "static" / "app.css").read_bytes(), media_type="text/css")

    @app.get("/static/enhance.js")
    async def enhance_js():
        return Response((HERE / "static" / "enhance.js").read_bytes(), media_type="text/javascript")

    return app


def _load(state: ServeState):
    try:
        return state.ctx.load()
    except ConfigError:
        return None
