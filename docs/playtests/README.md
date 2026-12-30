# AI playtests

AI testers play invented people who use Diagnoser from the first day to some months in. They can't see the code, the docs or this file: only pictures of the screen, a mouse, a keyboard and their own folders. A round shows where a person gets lost, what they misunderstand about their health, and whether they notice when the reader got a value wrong.

## Play a round

```powershell
uv run --group playtest python -m playtest.run
```

It needs Claude Code signed in (the testers run on that subscription) and Microsoft Edge. Useful choices: `--people linda,ruth`, `--visits 1`, `--model opus`, `--at-once 2`, `--people linda,linda` (the same person twice, each on their own machine), and `--probe-only` to check only that the testers are sealed. Three people over three visits took 586 turns. Start with one or two people, and add `--without ottoline`: a regular otherwise plays along in every round.

The round is written to `playtest/rounds/<time>/`, which git ignores. Read `report.md` first. Each person's folder holds, per visit, `actions.jsonl` (every action and thought), `pages.jsonl` (the text of each screen) and `shots/` (the pictures).

## Use a practice machine from another program

A program outside this repo can seat its own testers at a practice machine. No tester runs and nothing is spent here.

```powershell
uv run python -m playtest.machine build <folder> <person> --first-day 2027-01-04
uv run python -m playtest.practice <folder> 2027-01-04T10:00
uv run python -m playtest.machine arrive <folder> 1
```

- `build` makes the machine in a new or empty folder, for a person's key in `playtest/people.py` (`linda`, `ruth`). The first day is today unless you give one. Choose a folder outside the repository and your home, as a round does, and don't move it afterwards: the machine holds its own full path.
- `playtest.practice` serves it, sealed, until it is ended. It prints one JSON line per window to open: `{"open": url, "kind": "app"}` (or `"tour"`).
- `arrive` puts the next visit's papers there. Visits count from 0, `build` prepares visit 0, and the others come in order, once each. End `playtest.practice` first: both write the machine's notes.

`build` and `arrive` each print one JSON object: `folder`, `person` (the key), `name`, `first_day`, `visits` (how many there are), `visit` (the one it is now ready for), `sitter` (who sits down for it, now and then somebody else), `starts` (the time to give `playtest.practice`), `story`, and `folders` (the real paths of the `Documents`, `Downloads` and `USB drive` a tester may look in; show the tester nothing else in the machine). When something is wrong, there is one line on stderr, nothing on stdout, and exit code 2.

A visit's `restart` trouble is played by this repo's desk, so it doesn't happen here. The reading service's troubles do.

## Who plays

| Person | Computers | Medicine |
|---|---|---|
| Linda, retired school secretary | barely uses one | none |
| Marcus, software developer | expert | none |
| Ruth, ward nurse | barely uses one | works in care |
| Anand, physician who programs | expert | physician |
| Sam, shop owner | gets by | general knowledge |
| Dex, biohacker with 45 markers and 15 supplements | expert | general knowledge |
| Kaylee, fitness influencer, narrow window, skips text | comfortable | none |
| Noreen, who also looks after her father Walter | gets by | general knowledge |
| Alfred, 82, poor sight and shaky hands | barely uses one | none |
| Ottoline, retired map-maker with Parkinson's disease and frequent kidney stones (a regular) | gets by | general knowledge, knows her own illness |
| Gus, van driver, back after half a year with fifteen papers waiting | comfortable | none |
| Tilda, who has to put right what she got wrong last week (two visits) | comfortable | general knowledge |
| Edwin, 80; his granddaughter sets it up, then he is alone | barely uses one | none |
| Odile, hospital pharmacist who checks every strength and direction | comfortable | works in care |
| Wendy, who takes every mark for cancer | comfortable | none |
| Miroslav, whose English is for work and whose papers are in German | gets by | general knowledge |
| Bertram, retired lawyer who sends nothing to anybody | comfortable | general knowledge |
| Imelda, with a rare inherited fever and twenty-five papers of four years | comfortable | general knowledge, knows her own illness |
| Yara, who hopes to be pregnant and then is | comfortable | general knowledge |

**Regulars** play in every round unless `--without <name>` leaves them out, and the report sets them beside their own last rounds: ease, use, mistakes caught, where they got stuck, and each need's answer.

Most have three visits, Ottoline four: day 0, two to six weeks later, and two and a half to four months in. Between visits things happen: a new symptom, a changed dose, a new blood test, a doctor's appointment. `playtest/people.py` holds the stories. A story says what happened to the person, never what the app can do or which page to use.

## How it stays honest

- **Sealed testers.** Each is a `claude -p` run with no built-in tools, settings, plugins, memory or project files. Every run is checked against the list of tools it should have, and stopped if it has more. Before a round, a probe asks a tester to recite its context; a control run with your settings on must find your instructions, or the round isn't played.
- **A sealed app.** Testers use the real app in its normal mode, but on a practice machine: its own papers, records, keyring and app folder under `C:\health-practice` (or `DIAGNOSER_PLAYTEST_HOME`). It can't open your configuration, records or key, and the app has no internet: Gemini and the drug references are stand-ins, so a round sends no papers to Gemini and costs nothing there.
- **A movable date and time.** Each visit runs on its own day and starts at `Visit.at`: 10:00, or the hour its story names. The clock runs on from there. Until 26 December 2026 the real time of day was kept, so in a round played just after midnight the app refused Kaylee's and Noreen's "this morning" weight as being in the future. Those two refusals came from the clock, not from the app.
- **Forgetting.** Each visit is a new session. The tester carries over only what the person said they would remember. One thing stays on the desk: a slip that says where the reading key is, until the key is saved. Bertram has none, since whether to use the key is what he plays.
- **Planted mistakes.** The stand-in reader gets some papers wrong. The kinds are a wrong value, a lost decimal point, two swapped rows, a wrong unit, a wrong range, a wrong year, a row that never comes back and an allergy that never comes back, and a unit left blank (the one kind the app doesn't mark, so a round shows whether a person notices it alone; a flag left blank is marked when the value is outside its range). The report says for each whether the app marked it on the page the tester had open, in the app's own words, what the app should do, and whether the person put it right, accepted it, or never got that far. That is read from the page (`marks.py`), not from a list, so a check the app gains counts from the next round on. In the rounds up to 26 December 2026 the app marked every kind but a missed allergy and the mistakes about a medicine (another strength, a dropped dose time, a stop read as a start, an extra half tablet left out). Since then it checks medicines and allergies too, and marks or quotes each of those on these papers. No round has been played with that check yet.
- **Whose paper.** Some papers belong to somebody else in the household. The report says under whom each was confirmed.
- **Habits.** A person can carry traits, which the tester is told, and a `Seat`, which makes them real: a narrow window, a zoomed page, a blurred picture, clicks that slip beside the point, and a patience that runs out. The mouse pointer is drawn on the picture, so a person can see that a click slipped; `shots/` has the picture without it.
- **Needs.** After the last visit each person is asked what they wanted and couldn't do, and then goes through 8 to 12 needs of someone like them (a regular up to 17) (`needs.py`). The report's last table sets each answer beside the pages that showed the need's words. `--ask-needs playtest/rounds/<time>` asks the people of a round that is already over.
- **Closely watched.** A visit can carry a `Watch`: something in its story, such as a symptom that may be urgent, for which the report quotes what the person told the app, what its screens said, and what the person thought or did. The quotes are found by pattern, so read them in their place before drawing a conclusion.
- **Somebody else at the desk, and things that go wrong.** A visit can be done by another `Player`, who has their own memory. It can carry a `trouble`: the reading service refuses the key or stays silent, or the computer restarts while a paper is being checked. Papers can be phone photos (JPG, HEIC) or locked with a password. The story never announces these.
- **Put right.** `Visit.right` says how something should stand once the person has undone an earlier mistake. The report follows it from the first visit, so it also shows whether the mistake was made at all.
- **The doctor's side (off unless you add `--doctors`).** So far the model's safety check has refused every one of these sessions; a refusal is reported as no reading, and `--ask-doctors` asks again. A tester who plays a family doctor, an emergency doctor or a specialist gets only the printed pages of a brief, and two minutes. It is the last one the person saved, or else printed, or else previewed; if they made none, the harness makes the one their machine would give after the last visit, and the report marks it as never made by the person. The report sets what they took from it beside the illnesses and allergies in the papers, and beside wrong readings that were accepted. `--ask-doctors playtest/rounds/<time>` does it for a finished round, while its practice machines are still there, and writes `doctors.md`. A round played before the desk kept previewed pages gets a brief made again from the record, with every section on it.
- **Doctor's notes.** Later visits bring the doctor's summary: a changed dose, a stopped medicine, a new diagnosis, a test or referral to follow up, and one dose that disagrees with what the person was told. The report says for each fact whether the confirmed paper holds it, and whether it reached the medication list, the issues or the follow-ups.
- **Two views.** The report sets what the tester says beside what happened: pages opened, actions that changed nothing, words used that the person shouldn't know.

## What it can't tell you

- An AI is more patient than a person and reads every word. If it gets stuck, people will; if it copes, some people still won't.
- It plays not knowing something; it doesn't truly not know. The report marks words used out of character, but not subtler slips.
- It can't judge whether the app is medically right. The physician and nurse point at what to check; a clinician has to check it.
- A drop-down's list and a date picker's calendar are drawn by the browser outside the page, so the tester gets the list's lines as text, and types dates.
- A fact counts as reaching the medication list or the issues however it got there: the person may have typed it from what the story told them, not from the note. An issue counts only when its title or notes name the diagnosis. The disagreement counts when the app lists the two doses against each other, which needs the medicine logged and the note's paper confirmed, or when the person changed the logged dose to the note's.
- **Installing, updating and restoring a backup aren't covered.** Every story starts after someone else installed Diagnoser and pointed it at a folder of papers. Testers have no terminal, so a step that needs one shows up as a dead end.
- The browser is kept from one visit to the next (`browser-state.json` in the practice machine: cookies that last, so text size, appearance and a hidden tour card stay; the person picked is a session cookie and is dropped, as in a real browser). It is saved when the visit ends normally, so a visit cut off by the time limit loses its picks. The app's own port may differ between visits, so a page's local storage doesn't always carry over.
- Testers compare every number. A caught mistake that the app marked shows the marking works; an unmarked one shows a little more, but not that a tired person would notice it. A tester who notices one and can't put it right shows only in their notes.
- Print and Ctrl+P show the sheets that would come out. The printer picture in a PDF window does nothing.
- Edge's own "Downloads" window is kept off the tester's screen: the file lands in their Downloads folder under its real name, with a message. In headless Edge that window can't be closed, which froze two visits before 26 Dec 2026.
- The stand-in reads perfectly but for the planted mistakes, so real scan quality isn't tested.

Treat a finding as a lead: open the app, see it for yourself, then fix it. Once in a while, watch a real person do the same visit and compare.

## The parts

| File | What it does |
|---|---|
| `playtest/people.py`, `records.py` | the people, their stories and their papers |
| `playtest/world.py` | builds a practice machine |
| `playtest/machine.py` | builds one for a program outside this repo, and describes it as JSON |
| `playtest/practice.py`, `clock.py` | runs the real app sealed off, on a chosen day |
| `playtest/desk.py` | the tester's screen, mouse, keyboard and folders |
| `playtest/marks.py` | what the app itself points at on the page of a paper being checked |
| `playtest/tester.py` | starts a sealed tester and checks the seal |
| `playtest/regulars.py` | compares a regular with their last rounds |
| `playtest/doctors.py`, `make_brief.py` | the doctors who read a brief, and the brief made for a person who made none |
| `playtest/needs.py` | what each person would want, how they are asked, and the table |
| `playtest/signals.py`, `run.py` | the measurements, the round and the report |
| `tests/test_playtest_machine.py` | checks `machine.py`, and that `practice.py` serves what it built |
| `tests/test_playtest.py` | checks the seals, the stories and the measurements; the desk's browser actions have no test but the kept browser and a download (they need Edge and `--group playtest`) |

To add a person, add a `Person` to `people.py`, their needs to `needs.py`, and any new papers to `records.py`; the tests check that the story gives nothing away.
