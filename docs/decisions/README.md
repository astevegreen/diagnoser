# Decisions

Lasting choices about how Diagnoser works, with the reason and what was turned down. Read the entry before you change something it covers; if you still want to change it, add a new entry that says which one it replaces. The rules that follow from these are in [ARCHITECTURE.md](../../ARCHITECTURE.md).

- Newest last. Numbers are never reused. An entry too long for a few lines gets its own file here, linked from its number.
- "The owner" is the project's owner. Medical choices and scope are theirs (`AGENTS.md`).
- Nothing about a person or one set-up goes here.

## 1. Files are the record, and the database is a cache (Nov 2026)

Everything lives in plain files in the data root. Each computer builds its own SQLite database from them.

- **Why:** two computers share the files through a synced folder, and a live database there risks half-written files and conflicting copies.
- **Turned down:** one shared database. Encrypting the database alone, too: it sits beside the files it is built from, so that would add nothing. Disk encryption covers both.

## 2. Gemini only transcribes, on the paid tier (Nov 2026)

- **Why:** its terms don't allow medical advice, and on the unpaid tier people may read what is sent.
- **Turned down:** the unpaid tier. Vertex AI was not chosen, but could be looked at again.

## 3. What only the owner may do has no command (Nov 2026)

Confirming a list, ruling something out, clearing a warning and the like happen on the page or the phone form.

- **Why:** an AI agent can run any command with any flag, so a "yes" given on the command line proves nothing.

## 4. A decision follows its row by content, not position (2 Dec 2026)

A row of a paper is named by a hash of what it says, and each correction records what the row became (`rowkey.py`).

- **Why:** by position, dropping or adding a line above moved a person's decision to another result.

## 5. One importer, with a mapping file for each source (4 Dec 2026)

- **Why:** health platforms change their exports, and code for each one would never end.
- **Exception:** Garmin, whose export is an archive of several files.
- **Turned down:** live sync, for 1.0. Apple Health is put off.

## 6. Tables, notes and web pages are read as they are (4 Dec 2026)

- **Why:** printing one to PDF and scanning it adds reading mistakes to data that had none.

## 7. The agents' query tool stays strict (8 Dec 2026)

It reads named tables only, and functions that take text apart are refused.

- **Why:** cutting a text into pieces could carry a name past the check that masks it.

## 8. A second range beside the lab's, never instead of it (8 Dec 2026)

A person can judge results against ranges they accepted. The printed range stays the default.

- Drafts cite official US bodies, and do nothing until accepted. What isn't known for the day gives "can't judge", never a guess.
- **Agents get the stored verdicts** (10 Dec). The owner accepted that a run of them can place the birth month. A test with a range that depends on pregnancy or menopause is judged for agents without those periods, so no verdict can date one.
- **Turned down:** judging everything for agents from the birth year alone.

## 9. Anything dated after a ruling may reopen it (10 Dec 2026)

A possibility the person ruled out comes back only marked as reopened, with evidence dated after the ruling. A check-in counts.

- **Turned down:** counting only a test, a scan or a document.

## 10. Safety rules are drafts until each person accepts them (21 Dec 2026)

- **Why:** they are medical, and no clinician has reviewed them. The person sees the sources, and which words are the app's own.

## 11. Warnings read ticked boxes, never typed words (23 Dec 2026)

- **Why:** code can't tell "no chest pain" from "chest pain". An empty box is not a "no".
- **Turned down:** adding the boxes to the new-issue form, and reading the history answers.

## 12. Trust belongs to each result, and reading without a check ships off (24 Dec 2026)

Each lab result or measurement carries how it was checked (`trust.py`). A result read by a model may be used unchecked only when all of this holds:

- the person turned Auto-read on;
- it is a number, from a clinic's own digital lab PDF;
- no check on the reading raised a doubt about it, and its date is settled. Being outside the printed range is not a doubt;
- where the paper prints no range for it, a second model that passed the test read it alike. If a second model read the paper for any reason, it must agree on the row;
- nothing holds the whole paper: it may be another person's, it prints several possible dates, a line of it was left out, or its medicines or allergies couldn't be checked;
- a person has fully reviewed an earlier report from that lab;
- that model, with that prompt and those checks, read every report in the test set complete and as printed. A mistake that a check caught fails it too.

One wrong value stops automatic reading for that lab and model until the owner allows it again. Scans are left out until digital PDFs have proved themselves.

- **Turned down:** one trust value for a whole paper, since a paper can hold both kinds.
- **Added on 25 Dec:** *not checked*, for a row Review had folded away and nobody ticked. Until then it passed as checked.

## 13. Who wrote a paper is asked before anything is sent (24 Dec 2026)

A clinic's paper goes to be read as it is. A person's own notes or an AI chat are masked more widely, shown first, and sent only once approved.

- **Ideas are not facts.** What somebody only suspects is kept in its own table. Agents and the brief don't get it, because an AI that reads a guess would hand it back as a finding.

## 14. Diaries never reach agents (26 Dec 2026)

Neither the entries nor what they leave room for: a saved brief gives agents only a version made for them.

## 15. The app doesn't answer for the person (26 Dec 2026)

After a paper is checked, the app asks about each medicine on it and works out no answer.

- **Tried and taken out:** a first version worked out a "yes" from the paper's words. Its last check still found four ways to get that wrong.
- The same goes for a medicine's name: the app asks when a name looks wrong, and never changes it.

## 16. What 1.0 is (27 Dec 2026)

- **For an older person on their own, from the start.** Turned down: a helper sets it up, or the project's owner is the main user.
- **Possible diagnoses only through an AI the person connects,** local or by their own key. Without one, the app puts the records in order for a clinician or an AI to use elsewhere. Built-in connections come after 1.0. Turned down: the app working them out itself, or never showing any.
- **"Verified" means a person checked it.** What a clinician or a test established is a separate fact.
- **Medical rules:** each person opts in. No review by a clinician is needed before 1.0.
- **Older data:** the promise to keep reading it starts at 1.0, since nobody else uses the app yet.
- **If the project stops,** the records stay readable without the app.

## 17. Hide a paper by default, and delete it only on purpose (27 Dec 2026)

Taking a paper out hides it, and it can be put back. A second step, harder to find and confirmed, is "Delete Diagnoser's copy for good".

- It deletes what was read from the paper, in `staging/` and `verified/`. The log stays as it is, since it is only added to.
- It says plainly what stays outside Diagnoser.
- **Why:** hiding by mistake can be undone, and a person can still have a paper gone.
- **Built** in `delete_paper.py`.

## 18. What goes when a paper is deleted for good (30 Dec 2026)

Adds to 17. The delete takes every copy of that paper that Diagnoser keeps for itself, and nothing that also holds other work.

- **Goes:** its files in `staging/` and `verified/`, and the copies kept whole when it was taken out or moved to another person, however deep. The database is updated at once.
- **Stays, named on the page:** saved briefs (`exports/`), recorded possibilities (`differentials/`) and whole portal files (`imports/`) that hold a part of it. Also the log, backups, the original, and the synced folder's own bin.
- **A small marker** stops the app from offering the file again.
- **Turned down:** deleting those briefs, possibilities and portal files too, since a portal file can hold many other records; and waiting until after 1.0.
- **Built** in `delete_paper.py`.

## 19. One format changes before 1.0: no row is found by its place (30 Dec 2026)

A decision that names its row only by position stops applying. The folder name `verified/` and the order of `rowkey.LATER` stay as they are.

- **When:** before 1.0, while no records have to be converted.
- **Why:** an old entry can then never land on the wrong row (4), and the old way doesn't have to be supported for good.
- **Turned down:** renaming `verified/`. The name is also a status, and is in about 35 code files and 95 test files. Code reads a row's `trust`, not the folder. Reordering `LATER` would only cost decisions their rows.
- **Not built yet.**

## 20. The export for 1.0 is a full copy for the person (30 Dec 2026)

One button saves a page that any browser opens without the internet, plus spreadsheets.

- Each value has its date, its source paper and how it was checked.
- Diaries are left out unless the person ticks them.
- The page warns that the copy holds names and isn't locked.
- **Why:** it meets "readable without the app" (16) with the fewest choices.
- **Turned down for 1.0:** a cleaned copy for sharing, because a missed name can't be taken back. Its defaults stay in `PLAN.md` §6.2. Also spreadsheets alone, which are hard for an older person to read.
- **Not built yet.**

## 21. A file that can't be imported doesn't stop a backup (30 Dec 2026)

The backup is made with that file in it, as it is. This changes decision 12a, which refused the backup until every file in the inbox was sorted out.

- The backup never looks like one where everything went in. Its message, Setup, Home and `doctor` say how many files couldn't be imported, and Setup names each one and says why.
- The names stay on the computer that made the backup. The record the computers share, and the terminal, get only the count.
- It still refuses when an import refuses as a whole, such as with a damaged import key, or when a file can't be opened.
- **Why:** one stray file left a person with no backup at all, which is the greater loss.
