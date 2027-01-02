# When you add X, also check Y

For whoever changes the code, a person or an AI. Each list names the places that are easy to miss, and why it matters. The rules behind them are in [ARCHITECTURE.md](../../ARCHITECTURE.md), and those for one part of the app in [areas.md](areas.md).

- Paths are under `src/diagnoser/` unless they start with `tests/`, `docs/` or `tools/`.
- **No test** means that nothing fails if you forget, so check it by hand and say so in the pull request.
- If you find a missing step, add it here in the same change.

## A record type

A new table of facts read from papers, in `records.RECORD_COLUMNS`.

1. **Define it** in `records.py`: columns, required fields, allowed values, and where the row stands in its paper (`line`, `line_end`). Files with unknown keys are refused, so older versions can't open papers that use the table. `tests/test_rebuild.py`
2. **Add it last in `rowkey.LATER`.** Left out, every older paper's stamp changes, and the decisions people made on its rows come loose. `tests/test_measurements.py` checks that old keys hold. `tests/test_record_tables.py` holds the order.
3. **Raise both `SCHEMA_VERSION`s together** (`rebuild.py`, `evidence.py`), or an older database passes as current. `tests/test_set_range_events.py` checks that they agree. Forgetting both: no test.
4. **Teach the reader** in `contract.py`, and raise `PROMPT_VERSION` and `TEXT_PROMPT_VERSION`. Replies are kept by prompt version, so an old one would be used again. Reading old papers again costs money, so that is the owner's decision. `tests/test_contract.py`
5. **Scrub and check the text** in `extract.py`, `checks.py` and `textdoc.py`, or names go through and nothing compares the row with its page. `tests/test_extract.py`, `tests/test_extract_text.py`
6. **Portal files** (`fhir.py`): read the matching entry, or skip it and count it. Never guess. `tests/test_fhir.py`
7. **Dates.** A row without a date of its own must not borrow the paper's. See `date_order.FIELDS`. No general test.
8. **Could a row date a pregnancy,** in a number or in its text? Then it belongs in `measurements.WITHHELD_TABLES`. Withheld rows load last, so that the numbering shows no gap. Say which in `tests/test_record_tables.py`.
9. **What agents may read:** `query.READABLE`, `DOC_TABLES`, `ROWS_LEFT_OUT` and `NOT_SHOWN`, then the evidence in `evidence.py` and what a possibility may cite (`differential_record.KIND_TABLES`). Decide each one. A table left out by accident means an agent reasons without it. `tests/test_record_tables.py` fails until each is decided there.
10. **Review:** `review_words.OTHER_TABLES`, the field labels and choices, the form for adding a row, and the words that find its place on the page. `tests/test_review.py`
11. **Search and Trends:** `serve/search.py`, and the "not charted" counts in `trends.py`. Without them, "nothing found" is false. Search: `tests/test_record_tables.py`, `tests/test_search.py`. The counts: no test.
12. **Code that reads every table:** the allergy question (`allergy_words.py`), trust (`trust.py`), dropped rows (`rowdrop.py`), missing records and the brief. A link to another row names that row by its key, never by its position.
13. **An invented example** in `fixtures.py`, so the demo and the tests hold one. `tests/test_rebuild.py`

## An event kind

A new sort of entry in the log, `events/<profile>/`.

1. **Add, never edit.** Undoing is another event that names the first. Write it with `events.new` and `events.append`, and add the kind to `tests/event_kinds.py`: whose words it can hold, what agents see, and who reads it. `tests/test_event_kinds.py` compares that list with the code.
2. **Decide whether agents may know of it.** `query` shows a new kind by default: its id, its time and its name, never what was typed. That alone can say too much. Leave it out in `query.ROWS_LEFT_OUT`, or give it a general name in `COPIED_AS`. `tests/test_event_kinds.py`
3. **Leave no gap.** `COPIED_AS` numbers the rows afresh, so a missing number can't show that something was held back.
4. **Add it to `evidence.WATCHED`** if it changes the brief or what agents read, or old evidence passes as current. Leave it out if agents must not learn of it, as with diaries. `tests/test_event_kinds.py`
5. **Saved briefs.** Agents get only the brief's `for_agents` version. It must not differ because a hidden kind exists: rows cut to make room once gave a diary away. `tests/test_diaries.py`
6. **Whose words are they?** `allergy_log` takes a new kind for the person's own words, so an entry from an AI or a rule can hold back "No known allergies". List such a kind in `_NOT_THEIRS`. `tests/test_event_kinds.py`
7. **Rebuild.** Apply it in `rebuild.py`, and raise both `SCHEMA_VERSION`s if the result changes. Forgetting to raise them: no test.
8. **Naming a row of a paper:** use its key (`rowkey.py`), and add the kind to `untraced.KINDS`, so that a decision that loses its row is counted. `tests/test_rowkey.py`
9. **From the phone:** `phone.PHONE_KINDS`, the Form's script and `docs/phone-form.md`. An answer that can't be read is held, never dropped. `tests/test_phone.py`
10. **Two computers may import the same answer.** A field that holds another entry's id goes in `events._renamed`, or it can point at the copy that was dropped. A new field: no test.
11. **Older versions pass over a kind they don't know,** without a word. If that could give a wrong answer, say in the changelog to update every computer first.
12. **On the page:** the message after saving, search, the issue's timeline, and moving a paper to another person (`not_mine.py`).

## A page

The look is in [design-system.md](../design-system.md), section 7.

1. **Give it a place:** the sidebar (`NAV_GROUPS` in `serve/nav_pages.py`) or the upkeep list (`PAGES` in `serve/upkeep.py`), with a check that says "Couldn't check" when it fails. `tests/test_upkeep.py`
2. **The guided tour:** a step, or a reason to skip it ([tour.md](../tour.md)). `tests/test_tour.py`
3. **Switching person:** `PROFILE_SCOPED_PATHS`, or the switch leaves the page. Addresses that only take a form also need `_POST_ONLY_PREFIXES`. `tests/test_nav_and_profile_switcher.py`
4. **No health words in an address, a title or a log.** Send them in the form's body. Add a new page to the list in `tests/test_no_health_words.py` by hand.
5. **No scripts,** unless the page is listed in `_SCRIPT_PAGE_PATH`. Charts under `/trends/` have their own policy (`trends.chart_csp`). Add the page to the list in `tests/test_nav_and_profile_switcher.py` by hand.
6. **Saving** is a POST with the session cookie and the origin check. `tests/test_serve.py`
7. **Demo mode.** Decide what the page refuses there, and say so on it.
8. **Data that is behind, unread or from another version:** show a banner. Say "nothing" only when everything was read. A page that shows a result also says how it was checked (`trust.MARKS`). `tests/test_results_say_who_checked.py` covers the module that reads the result, not the page.
9. **A refused form keeps what was typed,** unless it holds an identifier (`serve/refill.py`).
10. **Words.** Name the button, not the command. A page's name in a banner becomes a link, so its address must exist. `tests/test_page_words.py`, `tests/test_banner_links.py`
11. **A box for symptoms** carries the emergency words beside it. Add the place to `tests/test_emergency_words.py` by hand.
12. **For an older person on their own:** large text, a narrow window, and one clear next step. `tests/test_text_size.py`

## An outside service

Anything that sends data off the computer. A new service, a new dependency and anything paid are the owner's decision.

1. **Send the least that works.** Drug services get names only: no person, date or dose. `tests/test_rxnorm.py`, `tests/test_labels.py`, `tests/test_dsld.py`
2. **Free text is refused, not masked,** when it holds a name or a date. `literature.check_scrubbed` is the model. `tests/test_literature.py`
3. **Ask first.** Nothing goes until the person presses or runs something, and anything automatic is off until they turn it on.
4. **Refuse in demo mode.** A new action: no general test.
5. **Check disk encryption first** (`gates.check_encryption`), on the page and in the command.
6. **Rebuild stays offline.** It reads saved replies only. `tests/test_rxnorm.py`
7. **A failure is not "no match".** Save nothing, count it, and say so.
8. **Limits:** a timeout, a cap for each run, and no retry that could be charged twice without saying so.
9. **Keys** stay in Windows Credential Manager (`keystore.py`), never in a file, a log or a page.
10. **Errors.** Show fixed words. `errors.redact` removes file paths only, not names or keys. `tests/test_leaks.py`
11. **Tell people.** Two lists say what leaves the computer: `README.md`, and [setup-windows.md](../setup-windows.md), section 3. Change both. `tests/test_shipped_docs.py`
12. **Block the network in its tests.** `tests/conftest.py` stops only the Gemini reader and the key store. No test.
13. **A request that holds a paper** is written down right before it goes (`sent_papers.record`), and doesn't go when that fails. One the person keeps on this computer never goes (`Entry.kept_as_note`). `tests/test_sent_papers.py`, `tests/test_keep_here.py`

## A medical rule

A warning, a drafted range or a check on a trend. The wording, the numbers and the choices are the owner's.

1. **Off until accepted, for each person,** on the page only. `tests/test_safety_rules.py`, `tests/test_ranges_page.py`
2. **Sources:** the body, document, year and address, with weak ones marked. Paraphrase, and be no less urgent than the source. `tests/test_safety_rules.py`, `tests/test_range_drafts.py`
3. **Mark the app's own words,** so nobody takes them for the source's.
4. **A choice the sources leave open** is shown and never filled in. No answer means no rule.
5. **The accepted copy stays in force** when the draft changes, and the page says that the draft changed. A new field goes in `safety_drafts._ADDED`, or every accepted rule looks changed. `tests/test_flare.py`
6. **It reads ticked boxes, logged medicines and codes,** never typed words. The boxes match the phone Form's. `tests/test_phone_signs.py`
7. **Never an all-clear.** Too little data, a file that can't be read or a damaged decision is said in words. `tests/test_flare.py`, `tests/test_safety_page.py`
8. **Late, corrected and removed entries** are judged again, without closing a warning nobody answered. `tests/test_safety_rules.py`
9. **Agents:** decide what they see. Set ranges reach them only through `set_ranges.for_agents`. `tests/test_set_range_agents.py`
