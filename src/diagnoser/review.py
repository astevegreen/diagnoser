"""The review screen's logic (PLAN §6 M1 review, §8 risk 1): the owner verifies staged documents.

One staged document per screen, with its page images beside its fields. The
page works without scripts (the CSP allows none), so it is keyboard-driven by
the browser's own means: Tab between fields, `accesskey` on the buttons.

- **The queue:** every `staging/<profile>/<doc_id>.json` holding a `record`
  and not yet verified, by profile then doc_id.
- **Resumable:** "Save draft" keeps the typed values in the staging file under
  `review.draft`, so a review left halfway opens where it stopped, on either
  machine.
- **Every field:** lab results, measurements, conditions, allergies, imaging studies,
  notes, follow-ups, the medications named, vaccinations and procedures each get a row of editable fields with a Drop box,
  so every field is confirmed against the image (PLAN §6 M1.3). Columns the
  owner doesn't type (`page`, a follow-up's status, a later RxCUI) are kept.
- **Added rows:** a measurement (a body scan's number, a vital sign), a
  vaccination or a procedure can be typed by hand with its page or line
  (`measadd-<n>-<field>`, `immadd-`, `procadd-`), so a report verified before
  their tables existed can be filled in through a correction, free. They go
  after the rows that were read, so no row moves.
- **Blood pressure:** one typed or corrected whole ("128/82") is split into its
  systolic and diastolic rows at verify, as extract splits one it read.
- **What happened:** a vaccination or a procedure must have a status, only one
  given or done has a date, and that date keeps the detail typed (a year, a
  month or a day). It never takes the document's date.
- **Who diagnosed it:** each condition of a document the owner or an AI wrote waits for the owner's word (ideas.py): a
  clinician diagnosed it, or it moves to `ideas`, or it is dropped. A clinic's condition whose own lines leave it in
  doubt offers the same choice, without waiting for it. These checks follow the author picked on the form, so changing
  the author changes them. A correction doesn't ask again about what was verified as the owner's.
- **Scores, cultures and antibiotics:** a questionnaire row needs its printed
  score, a culture an organism or a result, an antibiotic its organism and a
  value or a result. A maximum or a severity is never filled in.
- **Collection date:** a lab row, a measurement, a questionnaire, a culture or an antibiotic whose report prints no date of its own opens
  with the document's date, marked as such, for the owner to change or clear
  (owner, 3 Dec 2026). Only what the form sends is saved, but a row
  typed in by hand with no date takes the document's date, as its form says. A correction isn't
  prefilled: an empty date there is what the owner verified.
- **Highlighted:** rows with a check from extract (the same-row check, the
  two engines or two passes disagreeing, a flag against the range) are
  marked and named in words.
- **A draft belongs to one reading:** it is saved with a hash of the staged
  record, and a re-extraction (a new record) sets an old draft aside, so the
  screen always shows the reading its highlights checked.
- **Verify** writes `verified/<profile>/<doc_id>.json` (revision 1, this
  machine, the time) and appends a `document_verified` event, so the document
  moves from staged to verified (`rebuild`, `extract` and the queue all let
  the verified file win). The staging file is kept, marked verified, because
  it holds the cached transcripts. The
  record is checked against the schema, the date format and the scrubber
  first; a typed identifier refuses the save and names only its kind.

- **Reopen for a correction:** a verified document can go back through the
  screen. Reopening copies the verified record into the staging file as the
  record to review (prefilled, with no extract highlights: they named rows of
  the first reading), keeps every earlier verified revision in full under
  `revisions`, marks the staging file `reopened` and appends a
  `document_reopened` event. Until it is verified again, `verified/` keeps the
  current revision, so the cache doesn't change. Verify then writes revision
  n + 1 over it (`verified/` holds one file per document, PLAN §4.4) and
  appends `document_revised`, with what each changed row became (`rows`), so a
  decision named by row key (rowkey.py) follows its row. A decision recorded
  by position (every one from before row keys) can't follow, so a correction
  that drops a row at or before a row one of those names is refused: it would
  move them to another row.

Page images are rendered from the raw file into memory for each request and
never written anywhere.
"""

from __future__ import annotations

from diagnoser import date_order, rowkey  # noqa: F401
from diagnoser.dates import day_words  # noqa: F401
from diagnoser.errors import UserError  # noqa: F401
from diagnoser.events import append as append_event  # noqa: F401
from diagnoser.layout import DOC_ID  # noqa: F401
from diagnoser.paths import atomic_write_text  # noqa: F401
from diagnoser.review_words import (  # noqa: F401
    ADD_BLANK, ADD_MAX, ADDED, _ADDED_NAMES, AN_IDEA, _ANY_PARTIAL, _BASIS, CHECK_LABELS, CHOICES, _CODED, _CONTEXT_CODES, CONTEXT_LABELS, _DATE,
    _DATED, _DAY_FIELDS, DIAGNOSED, DOC_CHECK_LABELS, DOC_FIELDS, _DOC_TYPE_CODES, DOC_TYPES, EMPTIED, EVENT_TEXT, _fact_key, FIELD_LABELS, FILLED,
    FOLDED, _FROM_LINE, KIND_LABELS, LAB_FIELDS, labels, _LISTED, LONG_FIELDS, MEASURED_TEXT, _META, NONE_PRINTED, _ORDER_KEYS, OTHER_TABLES,
    PAGE_DPI, _PARTIAL_DATES, _PICK, _real_date, REOPENED, _REQUIRED, _ROW_MARKS, SAID, SAID_LABELS, _SCORED, SETTING_LABELS, shown, STATUS_LABELS,
    _tables, _text, THOUGHT_TEXT, _WHEN,
)
from diagnoser.review_files import (  # noqa: F401
    _author, _author_checks, check_page, _draft, _drawn_from, dump, is_reopened_current, is_staged, kept_revisions, load, _load_for,
    _norm_compare_val, _now, open_reading, _read_verified, record_hash, RecordChanged, _staging_from_verified, staging_path, take_author,
    UNREADABLE_STAGING, unseen_checks, verified_path, _wrote,
)
from diagnoser.review_counts import (  # noqa: F401
    _date_refused, _edits, silent_error_counts,
)
from diagnoser.review_pages import (  # noqa: F401
    _boxes_in, CROP_DPI, crop_urls, found_crop_png, _open_checked_pdf, page_png, page_sizes, pages_shown, row_crop_boxes, row_crop_png,
)
from diagnoser.review_form import (  # noqa: F401
    add_line, _add_rows, _added_rows, apply_candidate_date, apply_date_order, _can_add, _each_row_its_own_date, _emptied, _event_adds, _form_values,
    _leaves, _left_out_lines, _lines_added, _medicines_left, _not_checked, _order_fields, _prefilled, said_only_the_order, save_draft,
    _shown_candidate_dates,
)
from diagnoser.review_record import (  # noqa: F401
    verified_record,
)
from diagnoser.review_facts import (  # noqa: F401
    known_fact_decisions, _order_unsure,
)
from diagnoser.review_trust import (  # noqa: F401
    _auto_read_tier_counts, dates_in_doubt, doubts_note, _load_trust_context, not_checked_rows, paper_checked, row_marks,
)
from diagnoser.review_queue import (  # noqa: F401
    progress_counts, queue, queue_items, sample_items, _waiting_items,
)
from diagnoser.review_save import (  # noqa: F401
    _check_pins, _dates_again, decision_rows, dismiss, dismissed_items, DISMISSED_SHOWN, PIN_KINDS, pinned_rows, reopen, restore, verify,
)
from diagnoser.review_rulings import (  # noqa: F401
    allow_again, confirm_row, reject_row, stopped_labs,
)
from diagnoser.review_screen import (  # noqa: F401
    fallback_screen, ruled_out, screen, source_document, source_lines,
)
from diagnoser.review_mask import (  # noqa: F401
    emptied_note, mask_and_rescrub, PartialMaskError, refused_screen, _scrub_seconds,
)
from diagnoser.review_preview import (  # noqa: F401
    ai_preview, _project_verified_for_ai,
)
