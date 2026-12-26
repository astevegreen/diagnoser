# AI playtests

AI testers play invented people who use Diagnoser from the first day to some months in. They can't see the code, the docs or this file: only pictures of the screen, a mouse, a keyboard and their own folders. A round shows where a person gets lost, what they misunderstand about their health, and whether they notice when the reader got a value wrong.

## Play a round

```powershell
uv run --group playtest python -m playtest.run
```

It needs Claude Code signed in (the testers run on that subscription) and Microsoft Edge. Useful choices: `--people linda,ruth`, `--visits 1`, `--model opus`, `--at-once 2`, and `--probe-only` to check only that the testers are sealed. Three people over three visits took 586 turns. Start with one or two people.

The round is written to `playtest/rounds/<time>/`, which git ignores. Read `report.md` first. Each person's folder holds, per visit, `actions.jsonl` (every action and thought), `pages.jsonl` (the text of each screen) and `shots/` (the pictures).

## Who plays

| Person | Computers | Medicine |
|---|---|---|
| Linda, retired school secretary | barely uses one | none |
| Marcus, software developer | expert | none |
| Ruth, ward nurse | barely uses one | works in care |
| Anand, physician who programs | expert | physician |
| Sam, shop owner | gets by | general knowledge |

Each has three visits: day 0, two to six weeks later, and two and a half to four months in. Between visits things happen: a new symptom, a changed dose, a new blood test, a doctor's appointment. `playtest/people.py` holds the stories. A story says what happened to the person, never what the app can do or which page to use.

## How it stays honest

- **Sealed testers.** Each is a `claude -p` run with no built-in tools, settings, plugins, memory or project files. Every run is checked against the list of tools it should have, and stopped if it has more. Before a round, a probe asks a tester to recite its context; a control run with your settings on must find your instructions, or the round isn't played.
- **A sealed app.** Testers use the real app in its normal mode, but on a practice machine: its own papers, records, keyring and app folder under `C:\health-practice` (or `DIAGNOSER_PLAYTEST_HOME`). It can't open your configuration, records or key, and the app has no internet: Gemini and the drug references are stand-ins, so a round sends no papers to Gemini and costs nothing there.
- **A movable date.** Each visit runs on its own day, so reminders, trends and "last week" behave as they would.
- **Forgetting.** Each visit is a new session. The tester carries over only what the person said they would remember.
- **Planted mistakes.** The stand-in reader gets some papers wrong. The app points at each of them: a wrong value or a range read wider than printed marks its row, and a row that never comes back is quoted from the page as a line that wasn't read (a test proves it on these papers). None goes unmarked at the moment; `KNOWN_GAPS` in `reading_testset.py` lists the kinds that still would. The report says for each whether the person put it right, accepted it, or never got that far.
- **Doctor's notes.** Later visits bring the doctor's summary: a changed dose, a stopped medicine, a new diagnosis, a test or referral to follow up, and one dose that disagrees with what the person was told. The report says for each fact whether the confirmed paper holds it, and whether it reached the medication list, the issues or the follow-ups.
- **Two views.** The report sets what the tester says beside what happened: pages opened, actions that changed nothing, words used that the person shouldn't know.

## What it can't tell you

- An AI is more patient than a person and reads every word. If it gets stuck, people will; if it copes, some people still won't.
- It plays not knowing something; it doesn't truly not know. The report marks words used out of character, but not subtler slips.
- It can't judge whether the app is medically right. The physician and nurse point at what to check; a clinician has to check it.
- A drop-down's list and a date picker's calendar are drawn by the browser outside the page, so the tester gets the list's lines as text, and types dates.
- A fact counts as reaching the medication list or the issues however it got there: the person may have typed it from what the story told them, not from the note. An issue counts only when its title or notes name the diagnosis. The disagreement counts when the app lists the two doses against each other, which needs the medicine logged and the note's paper confirmed, or when the person changed the logged dose to the note's.
- **Installing, updating and restoring a backup aren't covered.** Every story starts after someone else installed Diagnoser and pointed it at a folder of papers. Testers have no terminal, so a step that needs one shows up as a dead end.
- Testers compare every number. A caught mistake that the app marked shows the marking works; an unmarked one shows a little more, but not that a tired person would notice it. A tester who notices one and can't put it right shows only in their notes.
- The printer picture in a PDF window does nothing; Ctrl+P works.
- Edge's own "Downloads" window is kept off the tester's screen: the file lands in their Downloads folder under its real name, with a message. In headless Edge that window can't be closed, which froze two visits before 26 Dec 2026.
- The stand-in reads perfectly but for the planted mistakes, so real scan quality isn't tested.

Treat a finding as a lead: open the app, see it for yourself, then fix it. Once in a while, watch a real person do the same visit and compare.

## The parts

| File | What it does |
|---|---|
| `playtest/people.py`, `records.py` | the people, their stories and their papers |
| `playtest/world.py` | builds a practice machine |
| `playtest/practice.py`, `clock.py` | runs the real app sealed off, on a chosen day |
| `playtest/desk.py` | the tester's screen, mouse, keyboard and folders |
| `playtest/tester.py` | starts a sealed tester and checks the seal |
| `playtest/signals.py`, `run.py` | the measurements, the round and the report |
| `tests/test_playtest.py` | checks the seals, the stories and the measurements; the desk's browser actions have no test |

To add a person, add a `Person` to `people.py`, and any new papers to `records.py`; the tests check that the story gives nothing away.
