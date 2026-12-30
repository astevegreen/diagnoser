# Architecture

What Diagnoser is, how it is meant to work, and what should stay true as it grows. Read it before you change how something works. It is for anyone who works on the code, a person or an AI.

- **Numbers are permanent.** Code and reviews cite them (`ARCHITECTURE 4.3`), so a number is never reused.
- **Today** marks a place where the code doesn't meet its rule yet.
- [Section 8](#8-what-holds-each-rule) names the test that holds each rule, or says "review only".
- "The owner" of a copy is whoever runs it. The project's owner decides anything medical, and the scope.

| Before you… | Also read |
|---|---|
| add a record type, an event kind, a page, an outside service or a medical rule | [the checklists](docs/architecture/checklists.md) |
| work on one part of the app, such as the brief, the phone form or the guard | its part of [the rules by area](docs/architecture/areas.md) |
| change something that looks odd, or bring back an old idea | [the decisions](docs/decisions/README.md) |
| touch real records, git or an agent's settings | [AGENTS.md](AGENTS.md) |
| change how a page looks | [the design system](docs/design-system.md) |

## 1. What it is, and for whom

**1.1 It puts a person's medical papers in order.** It reads them, lets the person check what it read, and keeps results, medicines and problems together over time. A clinician, an AI or the person can then use them.

**1.2 Version 1.0 is for an older person on their own, from the start.** No helper should be needed. *Today* one is, because of:
- a paid key for the AI reader, with billing;
- turning on disk encryption;
- looking after the backup key;
- setting up the phone form;
- changes that count only after **Update database** is pressed.

**1.3 It is complete without an AI assistant connected.** Only listing possible causes needs one. The AI reader, which turns pages into rows, is something else (5.2).

**1.4 Possible causes come only from an AI the person connects,** local or through their own key. Never from Gemini, whose terms don't allow medical advice. *Today* no AI connects inside the app; that comes after 1.0. An outside agent can hand possibilities in through `record-differential`, which checks them.

**1.5 It stays within these limits:**
- it has no way of its own to work out a diagnosis;
- what it lists are possibilities to discuss with a clinician;
- something ruled out never comes back unmarked;
- it gives no advice to start, stop or change a medicine or a dose.

Being a medical device is a non-goal. Whether these limits are enough once the app itself calls an AI is an open question, to settle before that is built.

**1.6 If the project stops, the records stay readable without the app.** *Today* they are JSON files, which few people can read. An export that anyone can open has to come before 1.0.

## 2. What it promises the person

**2.1 It repeats what the paper says, and never guesses.** What it can't read or place, it asks about or leaves open. A wrong value that looks right is worse than a missing one.

**2.2 "None", "unknown", "not read" and zero are four different things,** and it says which. An empty list may mean only that nobody has read the paper yet.

**2.3 It never reassures without having looked.** No warning doesn't mean all clear. A check that fails says "couldn't check".

**2.4 The person decides.** The app may ask and suggest. It doesn't confirm, correct or rule out anything for them.

**2.5 Every medical rule starts switched off.** That covers warnings, the flare check and drafted ranges. Each one cites its source, marks the words that are the app's own, and counts only for a person it was accepted for. No clinician reviews them before 1.0.

**2.6 Attention is limited.** Every card, badge and question uses some up. A new one has to earn its place, or take another's.

## 3. Words, checking and source

**3.1 How a value was checked.** Four words for people, over the five states in `trust.py`:

| Word | State in the code | Meaning |
|---|---|---|
| **Verified** | `confirmed` | A person checked it against its source |
| **Accepted** | `imported`, `auto_read` | Used without a line-by-line check. It always says how it arrived |
| **Not checked** | `not_checked` | It was on a paper somebody checked, but nobody looked at this row |
| **Waiting for review** | `needs_review` | Kept out of the records until a person decides |

*Today:*
- only lab results and measurements carry a state;
- an imported value prints with no mark, just like a verified one;
- the Duplicates page shows no mark on any value;
- the `verified/` folder and the status `verified` also hold accepted values.

**3.2 Verified means that it matches the paper.** It doesn't mean that the paper is right, or that a clinician agrees.

**3.3 Who says so is a separate question:** a clinician, a test, the person, an AI, or someone else. So is **whether it is established or only suspected.** A clinician can suspect something, and a person can be sure. *Today* the answers are spread over several fields: who wrote the paper, the basis and certainty of an allergy, and who raised an idea.

**3.4 Code reads a row's `trust`,** and never works it out from a date or a folder. A portal file has no checking date, and a mapped spreadsheet has one although only a sample of its rows may have been checked.

**3.5 The papers in the person's own folders are never changed or deleted.** Taking a paper out of the records hides it, and it can be put back. Deleting Diagnoser's copy for good is a separate, confirmed step that also says what it leaves behind ([decision 17](docs/decisions/README.md)). *Today* only hiding is built.

## 4. Where the truth lives

**4.1 The files are the record.** The database is built from them, and can be thrown away. A fact that is only in the database will be lost.

**4.2 Rebuilding gives the same result each time, without the internet.** So two computers with the same files and the same version agree, and a restored backup can be proved whole.

**4.3 Pages that read the log directly must agree with a rebuild** on the order of entries, on a phone answer that arrived twice, and on a line cut off while it was being written. Use `events.read`, never a reader of your own.

**4.4 Everything that reads the database says what it does when the database is behind the files.** It refuses, warns, or adds the newer entries itself. The brief and the evidence for an AI refuse. The agents' other commands (`query`, `doc`, `label`, and those that propose a test's code or a medicine) answer, with a warning beside the answer. The warning never comes from an entry agents must not learn of (5.4).

**4.5 A decision stays with its row.** A row is named by what it says (`rowkey.py`), and each correction records what the row became. The list `rowkey.LATER` only grows at its end, or older decisions lose their rows.

**4.6 The log is only added to.** Undoing is another entry, so what happened stays visible.

**4.7 Only known files belong in the data folder.** An unexpected one stops a rebuild, because it may be a conflicting copy of something that matters. A new kind of file is added to `layout.py` first.

## 5. Who sees what

**5.1 Nothing leaves the computer unless the person was told.** The full list is in the [setup guide, section 3](docs/setup-windows.md#3-before-your-own-records). The README has the same list.

**5.2 Gemini only transcribes, and is the only service that receives pages.** A person's own notes are masked, shown first and sent only once approved. A picture can't be masked, and the page says so. Lookups send the name of a medicine or the terms of a search, and no person's name or date. Saving a medicine refuses anything on the privacy list, and a lookup checks its name again before it is sent.

**5.3 AI agents read a cleaned copy, never the records themselves.** They get the tables and columns in `query.READABLE`, with names masked. The commands they may run on real records are in [AGENTS.md](AGENTS.md).

**5.4 What is held back leaves no trace:** no gap in the numbering, no count, and no date that can be worked out. This covers diaries and anything that would date a pregnancy.

**5.5 What only the owner may do has no command.** An agent can type any command, so a "yes" given there proves nothing.

**5.6 The page is for this computer only.**
- It checks the address it was called by, and where each change came from.
- The link that opens it works once, within a minute, and is never printed or saved.
- A page runs no scripts unless it is on a short list. Charts have a policy of their own, for the chart library only.

**5.7 No health words in an address, a title or a log.** Browsers and Windows keep those. *Today* some do:
- a chart's title names the test, and its address holds the test's code, or the name of the measurement or diary;
- a diary's address names it, `headache` or `bowel`;
- the address after saving a home reading says which kind it was;
- the gut microbiome page has the words in its address and its title.

**5.8 Real records need an encrypted disk,** because the files themselves are plain. A laptop refuses without one, and a desktop warns.

## 6. Two computers, versions and interruptions

**6.1 Each computer writes only its own log files.** They share a synced folder, and two writers in one file would make conflicting copies.

**6.2 A write that is cut short loses nothing that was saved before.** A file is written beside the old one, then put in its place.

**6.3 Data from a newer version is refused or reported, never misread or dropped in silence.** The message says to update this computer. *Today* a kind of log entry that the code doesn't know is passed over without a word.

**6.4 The promise to keep reading older records starts at 1.0.** Until then a change may break stored records, if its commit says so. From 1.0, each new file or kind of entry states what an older version does with it.

**6.5 People see days in their own time zone.** An evening entry belongs to that evening, not to the next day.

## 7. Map of the code

All in `src/diagnoser/`. Each layer may use the ones above it in this table.

| Layer | What it does | For example |
|---|---|---|
| Foundations | Paths, dates, settings, folders, the log, versions, scrubbing | `paths`, `dates`, `layout`, `events`, `versioning`, `scrub` |
| Papers and records | From a paper to checked rows | `inventory`, `extract`, `transcribe`, `review`, `records`, `rowkey`, `trust` |
| The person's data | Medicines, problems, allergies, ranges, warnings, lookups | `regimen`, `issues`, `allergy_log`, `set_ranges`, `safety_rules`, `rxnorm` |
| The database | Built from everything above | `rebuild` |
| What comes out | The brief, charts, evidence for an AI, agents' queries | `brief`, `trends`, `evidence`, `query`, `differential_record` |
| The page and commands | What people and agents use | `serve/`, `setup_page`, `cli`, `doctor`, `backup` |

**7.1 New code points one way.** A layer doesn't import one below it in the table, not even inside a function. *Today* older code does: three groups of modules import each other in a circle (74, 32 and 3 modules), held apart by imports inside functions. `inventory` also takes a class from `serve/`. Don't add to these: `tests/test_import_direction.py` lists them, and the list may only get shorter.

**7.2 `diagnoser/__init__.py` stays light.** The guard loads it each time an agent uses a tool.

## 8. What holds each rule

Tests are in `tests/`. "Part" means that a test covers some of the rule, and review covers the rest.

| Rule | Held by |
|---|---|
| 1.1 to 1.3, 1.6 | Review only |
| 1.4, 1.5 Possibilities and limits | Part: `test_differential_record.py`, `test_possibilities.py` |
| 2.1 Never guesses | Part: `test_extract.py`, `test_fhir.py`, `test_date_order.py` |
| 2.2, 2.3 Unknown, and no false calm | Part: `test_brief_unread_papers.py`, `test_upkeep.py`, `test_flare.py` |
| 2.4, 2.6 The person decides, and attention | Review only |
| 2.5 Medical rules start off | `test_safety_rules.py`, `test_flare.py`, `test_ranges_page.py` |
| 3.1, 3.4 Trust | Part: `test_results_say_who_checked.py`, `test_not_checked_rows.py`, `test_trust.py`, `test_trust_consumers.py`. Each module that reads results from the database passes on how they were checked, or is listed with the reason it doesn't. That a new page prints it, and anything read from the files: review |
| 3.2, 3.3 Meaning and source | Review only |
| 3.5 Originals | Review only |
| 4.1, 4.2 Files and rebuild | `test_rebuild.py`, `test_restore.py` |
| 4.3 Same reading of the log | `test_rebuild.py`, `test_phone_two_machines.py`, `test_event_partial_line.py` |
| 4.4 Database behind | Part: `test_evidence.py`, `test_brief.py`, `test_search.py`, `test_agents_told_behind.py` |
| 4.5 Decisions stay with their row | `test_rowkey.py`, `test_measurements.py`; the order of `LATER`: `test_record_tables.py` |
| 4.6 Only added to | Review only |
| 4.7 Known files | `test_layout.py`, `test_rebuild.py`, and `tests/conftest.py` after every test that uses the invented data folder |
| 5.1 What leaves | Part: `test_shipped_docs.py`, that the two lists agree. That nothing else leaves: review |
| 5.2 Gemini and lookups | Part: `test_contract.py`, `test_sending.py`, `test_rxnorm.py`, `test_labels.py`, `test_dsld.py`, `test_literature.py`, `test_lookup_names_checked.py` |
| 5.3 Agents' copy | `test_query.py`, `test_leaks.py`, and what agents may see of each table and each kind of log entry: `test_record_tables.py`, `test_event_kinds.py` |
| 5.4 No trace | `test_diaries.py`, `test_measurements.py`, `test_set_range_agents.py`, `test_event_kinds.py` |
| 5.5 No owner-only command | `test_cli.py` |
| 5.6 The local page | `test_serve.py` |
| 5.7 No health words | Part: `test_search.py`, for searches only |
| 5.8 Encrypted disk | `test_gates.py` |
| 6.1 Own log files | Review only |
| 6.2 Cut-short writes | `test_event_partial_line.py`, `test_backup.py` |
| 6.3, 6.4 Versions | Part: `test_version_skew.py`, `test_backup_page.py` |
| 6.5 Local days | `test_local_days.py` |
| 7.1 Direction | Part: `test_import_direction.py`, for new circles and for importing `serve/` from below it. The order of the other layers: review |
| 7.2 Staying light | `test_import_direction.py` |
