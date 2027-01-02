# Follow-ups

Owner decisions and the backlog. Delete an item once it is resolved, or move it to `docs/owner/follow-ups-done.md` when its reasons are worth keeping. Decision lists hold only what needs the owner (scope, money, identity, accounts, deleting data, anything medical), each with a recommendation, except that a new medical question carries none; a technical default an agent picks is recorded in its commit.

## Owner decisions open

- [ ] **A Remote Control server for Diagnoser** (root holds it back). `.worktreeinclude` copies the guard files into worktrees made by the desktop app, `claude --worktree` and subagent `isolation: "worktree"` (documented, code.claude.com/docs/en/worktrees: "every worktree Claude Code creates with git"). For Remote Control's worktree spawn mode it isn't documented. Recommend testing it once before turning the server on: start a Remote Control worktree session, check that `.claude/settings.local.json` and `.agents/hooks.json` are there, and that the guard refuses a command naming `.local`.

### Medicines (25 Dec 2026, `feat/medicine-questions`)

- [ ] **The wrong-name check lists marks without the doses** (technical, display). The check before a wrong-medicine fix compares the lab-chart marks with no periods or dose limits, so it can list a mark that a dose known to be low keeps off the chart. Found in the review of `feat/wrong-medicine-name`, 26 Dec 2026.
- [ ] **The question about a paper's other name asks about every brand linked to a generic** (wording, minor). An entry answered by hand with a paper line that names it in other words (a brand on the paper, the generic on the list) is asked about until "The name is right"; the offered name is the paper's line up to its strength or form (none when the line starts with a strength).

- [ ] **The words on a paper's medicines page** (medical wording, `feat/medicine-step`). Read them once in `paper_medicines.html`, `paper_medicine_form.html`, `_paper_line.html` and `paper_medicines.py`. Seven to look at closely. Options for all: 1. keep; 2. change.
  - "Compare the two first. The reading can have a number wrong, miss a part, or take a stop for a start. If they differ, go by the picture."
  - "Which was the first day without it?", with "If your last dose was on the 4th, that is the 5th."
  - "Leave my list as it is", which settles a line with no reason asked, also for all papers at once.
  - For a line read as stopped with no name like it on the list: "This was read as a medicine that was stopped. If you took it before and want to keep a record of it, add it on Medications and pick 'No, I took it before'."
  - For a change whose words were corrected on Review later: "You saved this from words that this paper doesn't have now: it was corrected since. Check that your list is still right."
  - When the list has an entry with a name like it: "Already on your list: ...", and "Your list already has ... This adds a second entry beside it. If it is the same medicine, go back and pick “My dose changed” or “It's already on my list”." It looks for the name the person typed too.
  - When the paper is gone: "That press saved nothing, because this paper's medicines can't be found now. Your list below is as it stands."

Technical, no owner decision needed:

- [ ] **A paper that uses a name from before a correction.** Its line waits on the paper's medicines page, where "It's already on my list" settles it, and later papers with the same words follow that answer. The comparison with the papers (`reconcile.py`) knows an entry by its present name and its drug code only.
- [ ] **Two computers saving at the same moment** (technical, low). The check that the list is still what the page showed holds within one computer. An entry the other computer made isn't seen until Google Drive has brought it, as everywhere on Medications.
- [ ] **Undo an answer about a paper's medicine line** (technical). An answer that changed the list is put right on Medications; the medicines page itself has no undo, for the reason in the next entry. An answer that changed nothing can be given again. A stop made there gets no "Undo the stop" button either, though Medications has one. When it gets one, the page must also drop that stop from "What changed on your list" (`paper_medicines._changes` doesn't read `STOP_UNDONE`).
- [ ] **An undo made by a build with the questions.** `feat/medicine-questions` can undo an answer (`reconciliation_undone`). This build passes that entry over, so a dose or stop undone there counts again here. No such build was handed out; the next one needs an undo that an older version can read, or a warning to update every computer first.
- [ ] **Small gaps when a FHIR file's allergy is read** (technical, low). "Drug allergy" with only a SNOMED or ICD-10 code, or with a blank display, prints as "Drug allergy" alone. Beside "No known allergies", a criticality or severity can stand by a note it doesn't rate, and a high criticality can be dropped. A severity goes on a reaction's note when that note is the reaction's only text.
- [ ] **Two entries with the same name.** The add form on Medications allows a second one. The phone Form shows the name once, so a list that ticks it for two current entries can't be confirmed from the phone, and the Phone queue page shows such an answer for the person to settle on Medications. Medications can't take all of them: a dose change or a stop dated before a later dose change or after a stop, a start of one being taken or dated before its last stop, or a list as of a past day. The comparison with the papers takes one of them, but a paper's medicines page lists both and lets the person pick. Both should be told apart, or the second refused as a correction to a taken name is.

### Safety rules (21 Dec 2026, `feat/safety-rule-drafts`)

All medical, so none carries a recommendation. The drafts are on the Safety rules page (`/safety`), each off until accepted there for one person. The messages were checked against their source pages on 21 Dec 2026; they are paraphrases, wording that is ours is marked beside the message, and six pages (two CDC, two American Heart Association, the 2006 joint guideline, Cleveland Clinic) were read only through a tool that summarises. The page itself asks the choices that fit side by side: how long after a fluoroquinolone, what its banner says to do, the Achilles urgency, how wide the chest pain rule is and what it says about pain that comes back, whether new numbness or weakness that isn't sudden also counts, when to ask the prescriber on starting a fluoroquinolone with a tendon problem open, the hot joint's scope and urgency, the biotin dose and pause note, and whether a new rule reads earlier entries. The questions below don't fit there.

- [ ] **Accept, or decline, each drafted safety rule** on the page: Achilles rupture, swollen calf, new tendon trouble around a fluoroquinolone, starting one with a tendon problem open, chest pain, sudden nerve signs, hot joint; signals for fluoroquinolones and tendons, statins and muscle, statins and tendons (disputed), biotin and lab tests.
- [ ] **Steroid injections near a tendon.** Not drafted: a signal can't see the route, so it would also mark a nasal spray, cream, inhaler or tablet with the same ingredient. Sources: FDA, [Kenalog-40 label](https://www.accessdata.fda.gov/drugsatfda_docs/label/2014/014901s042lbl.pdf), 2014 (may not be the latest); Pfizer, [Depo-Medrol label](https://labeling.pfizer.com/ShowLabeling.aspx?id=550), 2025; [UK Kenalog SmPC](https://www.medicines.org.uk/emc/product/6748/smpc), 2023 (product discontinued), which says not to inject the Achilles. Options: 1. wait until a signal can test the log's route and body site (a build task); 2. draft it now and accept the false marks; 3. leave it out. Decided 23 Dec 2026, the owner (option 1): wait. Nothing is drafted until a signal can test the route and body site; that check is the build task left here.

Technical, no owner decision needed:

- [ ] **Owner: add the Warning signs question to the phone Forms.** Until then a check-in sent with a Form trips no box rule. `docs/phone-form.md`, "Updating the script", **Warning signs and the check-in reminder (Dec 2026)** has the steps in order, in one list with the check-in reminder: update every machine, import once, paste the new `Code.gs`, add the question, run `refreshChoices`, look, and send one test check-in.
- [ ] **More lab codes for the biotin signal.** It lists the codes whose specimen (serum or plasma) was confirmed. Not added: free T4 83122-2 and 14920-3 (specimen not confirmed); troponin I 49563-0, 16255-2, 42757-5, 106733-9 and 106906-1; troponin T 48425-3, 6597-9, 106734-7 and 101911-6 (blood samples or rapid tests, or a specimen the check didn't record for the code). Whether each code is still active in LOINC wasn't confirmed for any code on the list, since loinc.org refused access.
- [ ] **Sources still open in the safety drafts.** A label for each statin other than atorvastatin; whether the 2006 joint guideline has been replaced; a source for "tell the lab and your clinician that you take biotin" (the FDA's 2019 notice is offline).

### Flare check (22 Dec 2026, `feat/flare-draft`)

**Built, and off until accepted:** a draft on the Safety rules page (`sr-flare`, under "Flare check") with two checks that are never joined: is the newest score unusual for this person, and is the rise as large as a published worsening figure. Once accepted for a person, both show above each issue's check-ins on the Issues page with their numbers and sources (`flare.py`). Recommendations are given here, unlike the other medical drafts, because the owner asked for help choosing (10 Dec 2026). Most papers were read as abstracts only.

- [ ] **Accept or decline the flare check, for each person** (medical), with one answer to each question on the page:
  1. **How large a rise is important?** 1. 2 points if the score is now 4 or more, else 3 (recommended: the only rule found that calls a flare from a rise in a pain score alone; Gossec 2016, doctors reading written cases of one spine disease, preliminary); 2. 2 points (Dougados 2017); 3. 1 point (Hui 2015, cancer care; inside the 1.6 to 2.8 points a repeated score moves by itself); 4. 30%, and at least a number of points you set.
  2. **How is the usual range worked out?** 1. a control chart, the average plus 3 times the usual step (recommended: NIST publishes the limit and guides say how few points it can start with); 2. the middle score plus 3.5 times the usual distance from it (NIST; no least number of points is given).
  3. **How many earlier days with a score?** 1. 5 (recommended: check-ins are few; rough limits); 2. 12; 3. 20.
  4. **How far back?** No source gives a time span. 1. all earlier check-ins (recommended: no number to make up); 2. only the last days, a number you set.
  - Owner, 23 Dec 2026: the recommended answer to all four (1: 2 points if the score is now 4 or more, else 3; 2: control chart; 3: 5 earlier days; 4: all earlier check-ins). Still open: the owner accepts it on the page, for each person; nothing is preselected or accepted in code.
- [ ] **Technical choices in it that no source settles**, marked so on the page: a day counts once, with its highest score; earlier days above the limit stay out of the baseline; the first check needs a rise of more than 2 points (borrowed from the error of a single score, Childs 2005); the second check compares with the middle earlier score, where the studies compared two visits; the gaps between days are ignored.
- [ ] **What the research leaves open:** when a flare is over (the page only says when a check was last met); figures for numbness, breathlessness and tendon pain; a baseline that starts in a bad spell, which the scores can't show.
- [ ] **Later, if wanted:** 1. leave it on the Issues page (recommended until it has run for a while); 2. a "this is a flare" mark the person sets (Costa 2019 defines a flare that way); 3. feed accepted flare days to `regimen_near`; 4. mark them on the timeline chart.

### From the issue history and clarifying questions (10 Dec 2026, `feat/issue-history`)

- [ ] **Clearing `clarify` for agents on real data.** It writes one proposal event (the questions) and changes nothing else; the owner answers or sets them aside on the Issues page. Until it is cleared, `/differential` lists the questions it would ask in its report. Options: 1. clear it after looking at the demo questions on `serve --fixtures` and the first real run's list in its report (recommended: you see what an agent would ask first); 2. clear it now; 3. keep it fixtures-only. Decided 21 Dec 2026 (option 1): not cleared until the owner has seen it on demo data.
- [ ] **Add the two new New-issue questions to each Form** ("What is it about?", multiple choice; "Where exactly?", short answer), as `docs/phone-form.md` says under "Body systems". The next choices refresh fills the body systems.

### From the 9 Dec 2026 release run (0.9.0)

- [ ] **Check the Genome report headers on the first real `import`** (#182): columns match as a set, from `docs/genome-formats.md`, and a mismatch shows as "a Genome report doesn't match the documented format". Structural-variant TSVs are left out (columns undocumented), and so are the JSON files (they repeat the TSVs).
- [ ] **Local MedGemma 2 backend for v2** (owner, 4 Dec 2026: deferred past v1; from #114). Broadened on 24 Dec 2026 by the v2 plan approval below: users can choose a local AI (privacy) or a frontier AI (capability) in Step 4, with the start time relative to v1 (`1.0.0`) confirmed with the owner if v1 is not yet finished. Evaluate Google's MedGemma 2 (E4B / 26B MoE, e.g. via Ollama) as an optional local backend for `diagnoser extract` (keeping raw PDFs off cloud APIs) and offline `/differential` runs, plus potential 2D medical imaging later. Blocked on v1 finishing (or owner approval to start early), checking desktop GPU/RAM headroom and quantized extraction accuracy, and keeping HAI-DEF weights out of the AGPL-3.0 share kit.

### From the 1 Dec 2026 overnight run

Decided 1 Dec 2026, the owner: "I approve all the recommendations from the decisions for owner." That covered the newest ten of this list, as summarised for the owner (the usage-push summary, question 13). Four of them needed the owner's own input. The out-of-range marker's wording came on 2 Dec 2026. The owner is researching the other three before answering, so they stay off: the red-flag rules, the flare threshold N, and the drift band with the `character` vocabulary. The other items here weren't in that summary and stay open.

- [ ] **What counts as a "flare"** for `regimen_near` (medical; #55). Approved 1 Dec 2026 (option 1), waiting on the owner's N. Not wired. Options: 1. severity N points above the baseline, with N picked by the owner (recommended); 2. a flare the owner marks by hand. 10 Dec 2026: the owner will give N and asked for help choosing it. 22 Dec 2026, the owner: two separate checks, statistical and a published important change; drafted, see "Flare check" above. Still not wired into `regimen_near`.
- [ ] **A fixed vocabulary for `character`** (medical; #55). It is free text for now. Options: 1. a fixed list the owner supplies; 2. keep free text. No recommendation: it is medical. 10 Dec 2026 (`docs/medical-decisions-10dec`): the owner asked for the best of both: perhaps a comprehensive dictionary that suggests items as the user types, while still taking free text, and asked whether there is a better option. Proposed (Claude, for the owner to weigh): the Issues page's chips and the Form's checkboxes with "Other" already give suggestions per body system with free text; add the person's own past words first, so a symptom keeps its word over time. Built in `feat/checkin-own-words`: the page's chips and the Form's checkboxes start with the person's own most used words (up to 8; on the phone, from active issues, any holding an identifier left out), then the body system's suggestions. Still open: whether to add type-ahead over a larger dictionary as well.
- [ ] **Owner: redeploy the phone Forms.** `phone/Code.gs` changed in #55 (the Issue dropdown), #58 (one Form per profile, stiffness in minutes) and #98 (a date left empty is the phone's day: check the script's time zone; until it is redeployed, an empty date stays the UTC day). Follow `docs/phone-form.md`, "Moving from the single Form", and run `uv run diagnoser import` before switching. The Phase 3 update (`docs/phone-form.md`, Phase 3 update) also needs the new `Code.gs` pasted in: run `setup`, turn Character and Triggers into Checkboxes with Other, and add the two new questions.

### From the 2 Dec 2026 autonomous run

- [ ] **Clearing `rebuild`, `record-differential` and `literature` for real data** (#103, #174), so `/differential` can run on it. `context`, `doc` and `label` were cleared on 6 Dec 2026 (AGENTS.md, Privacy). `literature` is the guarded PubMed search (#174): until it is cleared, the `/differential` skill searches nothing and cites only the papers the owner lists on the Issues page. Options: 1. not yet: read the prompt, the Possibilities page (#101) and its "Sent to PubMed" list on fixtures first (recommended); 2. clear them in AGENTS.md now. Decided 9 Dec 2026 (option 1): not yet. The owner looks at them on fixtures (`uv run diagnoser serve --fixtures`) first; the item stays open until the owner clears them. The fixtures now hold one: open the Possibilities page for profile `pa` (backlog: "Seed a differential in the fixtures"). Decided again 21 Dec 2026 (option 1): not cleared until the owner has seen each on demo data.
- [ ] **The 1 to 100 cap on results per test** in an issue's lab choice (`issues.LABS_PER_TEST_MAX`, `feat/issue-lab-choice`) is a technical pick; say if a different limit suits. Each lab choice shows on the issue's history and timeline chart since 25 Dec 2026.
- [x] **How long a one-time medication counts as current** (medical). An item with the frequency `once` (an injection, say) stays current until a stop is logged. Options: 1. the owner sets a number of days per item; 2. keep it until a stop is logged (the default now). No recommendation: it is medical. Decided 10 Dec 2026 (`docs/medical-decisions-10dec`): neither option as worded: build an option, when adding a medication, to give the anticipated date range or ranges it will be taken. Built in `feat/medication-planned-ranges`: the add form takes planned from–to ranges, and each item being taken has a Planned dates form to change, extend or clear them (event `regimen_planned`). It counts as current only inside them, and as stopped after the last day unless a stop was logged earlier; a `once` item's range is how long it counts. After pulling it, run Update database once; until then `context` refuses and the chart strip shows no medications.
  - [ ] **Planned dates on the phone Form** (backlog). The Medications page takes planned ranges; the Form doesn't, and its item list drops an item whose plan has ended. Add a ranges question to the Form's add/start section if planning from the phone is wanted.

### From the 4 Dec 2026 design talk

- [x] **Photos, Word files and saved web pages** (owner's request, 23 Dec 2026; `feat/photo-word-html-input`, `pictures.py`, `doclines.py`). Built without waiting for the inventory to count such files. A picture is read only after the owner marks it as a document on the Inventory page.
  - [ ] **A picture inside a Word file or web page isn't read** (technical). Review says one was left out; save it as its own image, or save the file as PDF.
  - [ ] **Large photos are capped at 89 million pixels** (technical). A larger one is listed as a problem; save it smaller.

### Set reference ranges (8 Dec 2026)

- [x] **A second range view: "My set range"** (scope beyond PLAN; medical ranges confirmed by the owner). Decided 8 Dec 2026, the owner. The owner gave the go-ahead on 10 Dec 2026; it was built as M1 to M7, below, and the brief offered it from 21 Dec 2026; the open items under them remain. Before this, every result was judged only against the range printed with it (`brief._outside`, `checks.check_flags`). The new view judges every result of a test, past ones included, against one range set from current guidance. The owner's answers:
  - **Source:** an agent drafts a starter list from official US guidelines and US lab-standards bodies, each range with its source and year. The owner accepts or changes each range on the page, and a drafted range counts only once accepted. International bodies (WHO and others) may come in a later version.
  - **Where:** a toggle on the trend charts and on the brief, between "Lab's printed range" (today's behaviour, unchanged) and "My set range". The view in use and each range's source are always shown. The brief says which range it used, so a set-range verdict never reads as the lab's flag.
  - **Two clocks:** a reading is judged against the current set range, applied to the patient as they were on the collection day: their age then, and any other variable the range depends on (sex, pregnancy, fasting, menopause status and the like). A reading never changes verdict because the patient is older now. Example, for an invented patient: a reading taken at 45 keeps the 40–49 verdict even if the range tightens at 50 and the patient is 52 today.
  - **Updating a range:** when the owner replaces a set range, past readings are judged again under the new range, still with their variables as of the collection day. The set-range view always means current guidance; the printed-range view never changes.
  - **A variable not known for that day:** no verdict, shown as "can't judge (missing: …)", never a guess.
  - **Age:** worked out from a birth month and year per profile, entered on the page and kept in the private data, never in code, tests or the repo. `private/profiles.toml` already holds an optional `birth_date`, set on the setup page and used by the brief's header and the scrubbers (`agent_scrub`, `share_check`), so this may need no new input; whether to reuse it, read to the month, is a technical choice at build time.
  - **Limits known up front:** only tests mapped to LOINC with a known standard unit can take a set range, and a test without one falls back to the printed range, marked. Some tests have no single current range: risk-based targets such as LDL, or method-dependent ranges such as some enzymes. The draft says so for each, and the owner decides.
  - **The plan** (10 Dec 2026) is in seven milestones, M1 to M7; it is kept outside the repo, and its open questions for the owner are listed below as they come up.
  - **M1 built** (`feat/set-range-judge`, 10 Dec 2026): the pure model, `set_ranges.py` and `range_drafts.py`, with no cache, page or CLI; PLAN §6.5. Nothing on the page changes yet. The pregnancy and menopause vocabularies stay empty for the owner, and `DRAFTS` is empty until M4.
  - **M2 built** (`feat/set-range-events`, 10 Dec 2026): the owner's accepts, withdrawals, kept-printed tests, condition periods and fasting marks are per-profile events, replayed at rebuild into `set_ranges`, `set_range_printed`, `range_conditions` and `set_range_verdicts`; no birth month or age is stored, only verdicts. No page writes them yet (M3), and `context` refuses after one until a rebuild.
  - **M3 built** (`feat/set-ranges-page`, 10 Dec 2026): the Set ranges page under Settings (accept as written or with your own numbers for the ticked profiles, withdraw, keep the lab's printed range, pregnancy and menopause periods from the vocabulary only, fasting marks), and Sex on Setup. Profiles are ticked in advance by the draft's sex (question 9a, taken as recommended); the owner can change any tick. With `DRAFTS` empty the page says the table is empty.
  - [ ] **The page's wording** (the owner's call). Lines such as "no numbers: the lab's printed range stands", "age under 50", "accepted …; the draft has changed since", and the empty state's "an official US guideline or lab-standards body" are neutral by design; say if any should read differently.
  - **M5 built** (`feat/set-range-charts`, 10 Dec 2026): a "Range on the charts" switch on Trends (Lab's printed range or My set range, plain links, no cookie). The set view draws your set range as steps with the source and year in every hover, breaks where a reading can't be judged or keeps the lab's printed range (drawn dotted), and shows a banner while the database is out of date. The printed chart is unchanged, byte for byte.
  - [ ] **The printed chart page has no switch to the set view** (technical). It stays byte for byte as before; Trends and the set chart carry the switch. Adding one means re-recording the golden in `tests/test_trends_set_view.py`.
  - [ ] **Verdict words on the set-view charts** (the owner's, with `SET_FLAG_WORDS`, 9b.6). The hover never says within, above or below; the steps show where a value sits. Say if the hover should carry your words once you supply them.
  - [ ] **The set view's colours and its "no set range yet" banner** (the owner's look). Values blue, set range green, the printed fallback grey and dotted; Trends in the set view says when a person has no accepted set range and links to Set ranges. Either is easy to change or drop.
  - **M4 built** (`feat/set-range-drafts`, 10 Dec 2026): the drafted table, 89 rows for all 70 tests. 31 are guideline cut points (ADA A1c and fasting glucose, CDC 1998 anemia cutoffs for hemoglobin and hematocrit by age and sex, NKF eGFR, IOM vitamin D, ATP III total cholesterol and triglycerides for adults, AHA hs-CRP), 5 are risk goals (LDL, non-HDL, HDL by sex), ALT, AST and ALP carry no numbers (each lab's own limit, ACG 2017), and the other 50 keep the lab's printed range (CLSI EP28). A second agent checked every number and bound against its cited source: all match. Nothing is judged until you accept a row on Set ranges. Since 21 Dec 2026: 90 rows for 71 tests (29 cut points, 53 on the printed range), with fasting glucose added and the three MDRD eGFR codes moved to the printed range.
  - [ ] **The LDL goal comes from AHA's release, not the guideline's text** (technical). The 2026 ACC/AHA guideline (doi 10.1161/CIR.0000000000001423) refused automated reading; AHA's release and three ACC summaries agree on below 100. Re-check the two LDL rows against the full text when it can be opened.
  - [ ] **Which lipid goal applies** (the owner's, medical). LDL and non-HDL have lower goals at high and very high risk (LDL below 70 and 55; non-HDL below 100 and 85); the drafts carry the goal for borderline or intermediate risk, and their notes name the lower ones. You can change the numbers when you accept, or keep the lab's printed range.
  - [ ] **Total cholesterol and triglycerides rest on ATP III (2001)** (technical). NHLBI's ATP III page points to the 2013 ACC/AHA guideline, which sets no population cut points; look for a newer US body's numbers. Triglycerides needs a fasting mark on the draw, so a draw without one is "can't judge" (the 2026 guideline's non-fasting risk enhancer was seen only in a secondary source and isn't drafted).
  - [ ] **Pregnancy rows** (the pregnancy vocabulary exists since 26 Dec 2026, `feat/range-condition-states`). CDC 1998 Table 6 gives hemoglobin and hematocrit cutoffs by week and trimester, and ADA has pregnancy criteria; both were left out while the vocabulary was empty and can now be drafted, by trimester (the vocabulary has no weeks). The same step can give the not-pregnant rows their condition: their notes (`range_drafts._NOT_PREGNANT`, `_NOT_PREGNANT_CDC`) still say the vocabulary is empty, left so on purpose since a changed note changes the draft's hash and marks accepted ranges as changed since.
  - [ ] **No drafted numbers for thyroid tests** (technical). No US body's population interval for TSH, free T4 or T3 could be verified; ATA's pages point to each lab's own interval, so these keep the printed range.
  - **M7 built** (`feat/set-range-agents`, 10 Dec 2026): what agents see. `context` (bundle 6) gives each lab result its set-range verdict, worked out from the birth year, sex and fasting marks alone: no birth month, no pregnancy or menopause period, no range id or age band. `query` reads the accepted ranges except those conditioned on pregnancy or menopause, never the verdicts, periods or kept tests. Your own pages keep the month-precise verdicts. Question 9a.1 (do agents see pregnancy and menopause) was taken as recommended, no, and one step stricter: a range conditioned on either is never judged for agents.
  - **M6 built** (`feat/set-range-brief`, 10 Dec 2026): the brief's set-range view, chosen with a "Ranges:" radio on the preview and Briefs pages, carried by Save as PDF, and `brief render <profile> --view set`. The labs heading always names the range used; the printed brief is unchanged apart from that line. In the set view the Range cell shows your set range and its source key, the Flag cell your word, a can't-judge row what is missing, and a row on the lab's printed range a †. The set view stays hidden until you supply the marker words.

### Wearable CSV import (M2c, 8 Dec 2026)

Built in `feat/wearable-csv-import`: the metric table (`biometrics.METRICS`), wide and long mappings that name a metric and unit per column, the import of a matching CSV in `inbox/` into `biometrics_daily`, and the preferred source per metric (the Source map page; the view drives the Garmin page's "Other daily measurements" table and `context`). Google Fit's Takeout daily summary is the first source in mind; `docs/wearables.md` walks through it.

- [ ] **A source that copies the other** (Fit reading Garmin's steps through Health Connect, say). When more than half the days both report match exactly, the median absolute deviation is 0 and the limits close on 0 %, so any day that differs at all, by one step or one bpm, is shown beside the pick. Whole-unit readings that are mostly equal (resting heart rate in whole bpm) do the same. Options: 1. keep it, and look again once a second real source is imported (recommended: the page shows the limits, so "0.0 % to 0.0 %" explains itself, and a copy that differs may be worth a look); 2. a floor on the limits' half-width, one number for every metric (1 %, say); 3. when the MAD is 0, fall back to 1.2533 × the mean absolute deviation (the usual robust fallback), which helps little with whole-unit readings.
- [ ] **Clearing `source headers` and `source propose` for agents on real data.** PLAN §6.3 has agents propose a mapping from a scrubbed header row, but `source` isn't on the cleared list (AGENTS.md, Privacy). Until it is, the owner runs `uv run diagnoser source headers` and pastes the header row, or writes the mapping by hand. Options: 1. clear both after previewing `source headers` on one real file (recommended: it prints only a scrubbed header row); 2. keep them owner-only. Decided 21 Dec 2026 (option 1): not cleared until the owner has seen each on demo data.

## Shared tooling (chore/shared-tooling, 29 Nov 2026)

What `.worktreeinclude` and the settings do, from the claude-code-guide answer (code.claude.com/docs/en/worktrees, 29 Nov 2026):
- It uses `.gitignore` syntax and copies only files that are both listed and gitignored. A `WorktreeCreate` hook replaces the default worktree logic and skips `.worktreeinclude`, so a hook added later must copy the two guard files itself.
- A desktop-app worktree session reads settings, hooks and agents from the **main checkout's** root; `CLAUDE.md` loads from the worktree. So `.claude/settings.json` and the agents take effect in desktop worktree sessions only once this branch is in the main checkout, and the guard there comes from the main checkout's `settings.local.json`.

- **The git hooks are guarded at user level** (owner, 31 Dec 2026): `~/.claude/hooks/git-hooks-guard.mjs` replaces this repo's `hookspath-ask.mjs`. It refuses `--no-verify`, `git commit -n`, a command that names `core.hooksPath` (a plain read passes), and shell commands or edits that name `.git/hooks`. It fired live beside the data guard on 31 Dec. It is plain patterns by choice, so it misses what the old hook caught in a split spelling, a config include or a git config file edited directly. It is set up per machine, so a new clone doesn't bring it.

### Left out, and why
- **No Antigravity second look** (owner, 29 Nov): `agy.mjs`, `gemini-audit.mjs`, `second-look*`, `rails.mjs` and `.agents/rules` stay out. The plan was agreed with Antigravity over agent-bridge. `GEMINI.md` came in on 31 Dec (owner) as a short pointer to AGENTS.md: Antigravity may author pull requests here, still with no second look.
- **`quick-check.mjs`** (JS lint on edit): Diagnoser's code is Python.
- **`env-check.mjs`**: `uv run diagnoser doctor` covers the machine checks.
- **A Stop gate:** flashcards has none. Root's decision on one verify command was due 5 Dec and that date has passed; this repo has no Stop hook of its own (the handoff reminder is set up at user level since 31 Dec 2026). Revisit if the other repos adopt a verify gate.
- **`worktree-guard.mjs`**: not part of this port; revisit if parallel sessions start editing the main checkout by mistake.
- **A `.githooks` pre-push:** setting `core.hooksPath` would stop `.git/hooks/pre-commit` (the data guard) from running, and CI runs the same tests on every PR. The user-level `git-hooks-guard.mjs` refuses a command that names it.

## From M2a RxNav (30 Nov 2026)

- [ ] **The first real `import --refs`** sends drug names to RxNav (PLAN §5.2 allows names only). The tests replay hand-written responses in RxNav's documented shape. Check the first real lookups resolve as expected (an ingredient to itself, a product to its ingredients) before relying on the codes.

## From M2a labels (30 Nov 2026)

- [ ] **The first real `import --refs`** also fetches openFDA labels for each regimen ingredient (names only). The tests replay hand-written responses in openFDA's shape. Check that a real label splits into numbered paragraphs (`7.1`, `7.2`, ...) as the filter expects, and that a 404 for an unknown name is cached as "no label".

## From M2b Garmin (1 Dec 2026)

- [ ] **Units on a real export:** the owner checks on the Garmin page that weekly distance, time and pace look right (centimetres and milliseconds converted to km and min/km). The archived zip can be extracted again if they don't.
- [ ] **Losing `private/import_key.txt`**, or both machines making one before Drive syncs it, counts activities twice. It is backed up with `private/`.

## From the 2 Dec 2026 autonomous run

**For the owner, before the next real run**
- [ ] **Update every machine before correcting a document** (#72). A decision names its row by content since #72 and #90; older code on the other machine would break that chain, and the decision would show as undone. Reload any open page after updating.
- [ ] **Check the first DSLD lookups** (#87: DSLD was never called, and its reply fields come from its documentation): at the first real `import --refs`, see that a common vitamin resolves and what an unknown name returns.
- [ ] **`share-check` on real data:** its review list also looks for health terms word by word, so it may be long.
- [ ] **The Briefs page's PDF link under the strict CSP:** the page images work; in the app's browser pane the PDF link opened a blank tab. Try it in Edge. Update 9 Dec 2026: the app's browser pane has no PDF viewer and treats a PDF as a download, so the blank tab was the pane, not the app; Edge is still unchecked.

**Backlog**
- [ ] **Phone answers from before #102 stay as they were:** events already queued aren't rewritten, and raw responses in `imports/phone/` are kept as sent. A queued name that was masked can only be dismissed, and a check-in whose issue title was saved before an identifier was listed stays unmatched until the issue is renamed.
- [ ] **A phone entry timed a second after its item can tie with another machine's start** (#91): it is queued, and nothing is lost. A ticked list naming an item added later can only be dismissed.
- [ ] **More dose texts and ranges are left to the owner, by design** (#100): a strength alone ("40 mg/0.4 mL"), "2 tablets (20 mg)" and "1 tablet every 6 hours, max 4 a day" are listed as mismatches, and "<200 mg/dL (desirable)" gives no bound.
- [ ] **Trade-offs of the identifier spellings** (#108; the numbers are made up): a listed "12-345" leaves 12.345, which could be a lab value (agent commands mask it, as before); 8 digits that match a birth date with odd separators can be masked; part of a longer ID can stay beside a masked respelling ("[redacted]-01"); a respelling SQL reads as an exponent is missed, as before; a run of results whose digits match a listed ID of 7 digits or more can be masked; and a number that equals the first 5 or more digits of a long ID (a phone number also with the country's 1 in front) is masked, with the point in any place (a listed 415-555-0199 masks a step count of 41555 or 14155, and 415.55).
- [ ] **`context` sends every test's newest six results**, unless the owner chose otherwise for the issue (#85, `feat/issue-lab-choice`): which labs matter to an issue is a medical call. Flares aren't marked (the drafted flare check stays on the page), genome findings are listed without any pick for relevance (since 9 Dec 2026, at most 50 rows per report and variant bucket), and the owner's typed notes are in the bundle, so a name in neither `identities.json` nor `profiles.toml` isn't caught.
- [ ] **The `/differential` prompt has never been run with a model** (#103): only its structure and the commands around it are tested, on synthetic data.

## UX Overhaul Roadmap (6 Dec 2026)

Informed by a first-time set-up and trial analysis. Keep the stack light (plain HTML/CSS with minimal progressive enhancement, no heavy JS build).

## From the 12 Dec 2026 improvement push

- [ ] **Re-reading FHIR bundles imported before `fhir-import-2`** (`fix/fhir-value-types`). `import` now keeps integer, ratio, range, boolean, date, time and period values and one row per `component`, and counts an observation whose value it can't read (`valueSampledData`) apart in its summary. A bundle imported before this is "already imported" (same file hash, same doc_id), so its verified document keeps only the quantity, string and coded values it had; the others stay missing until it is read again. The archived original is in `imports/<profile>/fhir/`. Needs a re-import path: for each verified document with `extractor_version` `fhir-import-1`, read its archived bundle and write a new revision (a `document_revised` event, so row keys and owner decisions follow their rows), rather than deleting and re-adding the document. Running it on real data waits on the owner (a write command).
- [ ] **`value_not_first_on_row` on a code, a qualifier or a bare range before the result** (`fix/same-row-checks`). The first result after the name is the first token holding a number, dates and times aside. A short code or qualifier printed between the name and the result ("Name 01 91", "Glucose 2 Hr 140") or a range without parentheses printed before it ("Name <100 91") is taken as the first result, so the real one is highlighted. Bare 1- or 2-digit numbers stay results on purpose (a 2-digit glucose).
- [ ] **The condition-name checks refuse many official ICD-10 titles** (12 Dec 2026, `fix/literature-standard-names`). The records' name for an ICD-10 code goes into a query only as a bare name of at most 6 words with no comma, bracket or other mark, so titles such as "X, unspecified" or "Essential (primary) …" are refused. It fails safe: the refusal says to search by the label, which carries the condition. Option: a public ICD-10 title table, keyed by code, as the source of the name.
- [ ] **The Notion page id in AGENTS.md is not a share-check needle** (12 Dec 2026, `feat/share-check-identity`). AGENTS.md keeps the Notion inbox page id and still ships in the kit; only the git user, email and remote owner are needles. Should the page id move out of AGENTS.md (to an export-ignored file), or become a needle?
- [ ] **Revise `PAGE_COST_USD` if `extract --probe` reports thinking tokens** (`feat/extract-probe`, 12 Dec 2026). The probe prints the thinking-token count of one synthetic page. If it is above zero, the model thinks by default, thinking is billed as output, and the per-page estimate in `extract.estimate` is low: revise `PAGE_COST_USD` in a separate change.
- [ ] **Fixture profiles carry only `birth_year`** (12 Dec 2026, `fix/doctor-birth-date`). `doctor` now warns, and Setup keeps the profile step to check, for a profile with no `birth_date`. `fixtures.py` gives `pa` and `pb` only a `birth_year`, so tests that need the profile step Done add a `birth_date` by hand. Give the fixtures a `birth_date` once the DOB masking of fixture text has been reviewed (it would mask a printed date in fixture documents, which the over-mask fixes in #106 and #108 are sensitive to). Tried 17 Dec 2026 (`test/followups-test-gaps`, `birth_date` 1979-04-17 and 1981-09-03): 78 tests in 16 files broke. Most add `birth_date` by hand and then hit a duplicate-key TOML error; the rest assume a profile with no birth date (doctor's warning, Setup's "To check" badge, and the set-range "can't judge (missing: birth month)" verdicts in `test_set_range_*`, `test_brief_set_view`, `test_trends_set_view`). The change needs those tests rewritten to drop or blank the date, so it was left out.

- **OCR skew: median per line, and bent pages** (`fix/ocr-skew-row-grouping`, 12 Dec 2026). `checks.page_skew` takes the median over words, so a line with many word boxes weighs more than a short one; a median per line would resist one wide line at its own angle. A page that is bent rather than rotated (a phone photo of a curled sheet) gives disagreeing angles, gets no correction, and stays as exposed as before. The real skew of scans has not been measured.
- [ ] **Version skew on `private/backup_state.json`** (`feat/shared-backup-state`, 12 Dec 2026). Code from before the shared backup record treats the file as unexpected and blocks backup, inventory and rebuild ("1 unexpected"). Update every machine (git pull, uv sync) before the first backup.
- [ ] **Check each person's privacy list on Setup** (owner, once `fix/privacy-list-boxes` is running). Names dropped by such a save could have gone unmasked in documents read in since 6 Dec 2026. An earlier copy may be in a Diagnoser backup or in Drive's version history.

## From the 21 Dec 2026 improvement talk

The owner put these seven on the build list on 21 Dec 2026, from a brainstorm of ways to make the app more useful (search and "ask my records" are one of them, in two entries). Nothing is built yet. "Default" marks a technical or design choice the builder starts from; the owner can change it. Suggested order: the everyday view and "No loose ends today" together (both change the sidebar and Home), then panel names and search (small, and nothing new leaves the PC), then the safety rules (their pace is the owner's reading time), then the missing-record finder (it shares the follow-up scanner with panel names, and needs records whose contents have been read into rows) and one-line phone logging.

- [ ] **Fill the empty safety rules, drafted for the owner to accept** (medical).
  - **Built (`feat/safety-rule-drafts`):** seven red flags and four signals drafted with sources, the Safety rules page, warning-sign boxes in the check-in and the phone note's draft, and a line on the Issues page saying whether any rule is in force. **Still open:** accepting or declining the drafts on the page. The owner chose no drift rule and answered the other questions under "Safety rules" near the top of this file on 23 Dec 2026.
  - **Today:** red flags (`redflags.RULES`) and drug and lab signals (`signals.TABLE`) are built but hold no entries, so they never fire. Drift is only a placeholder (`brief.BASELINE_BAND`), and stays one: the owner chose no drift rule (23 Dec 2026).
  - **Decided 21 Dec 2026, the owner:** an agent drafts them from published guidelines and drug labels, and the owner accepts, changes or declines each one, as with set ranges. This replaces "the owner supplies the table" (1 Dec and 10 Dec 2026) for these three. The flare threshold, the `character` vocabulary and red-flag rules on history answers (10 Dec 2026, above) are not part of it and stay with the owner. (22 Dec 2026: the flare check is drafted too, see "Flare check" above.)
  - **Build:** drafts in the repo, each with its source (body, document, year, URL), the exact condition it tests, and the banner or effect wording; a page to accept, change or decline them, on the Set ranges pattern (`range_drafts.py`, `/ranges`). A draft does nothing until it is accepted, and the CLI can't accept one. When a draft's text changes later, the accepted copy stays in force and the page says the draft changed, as Set ranges does; a safety rule never switches off silently. Each red-flag rule ships with a table of test cases (PLAN §7).
  - **Start from** PLAN's own subjects: §5.3 for red flags (chest pain, a new neurological deficit, fever with a hot joint, tendon rupture, a fluoroquinolone with new tendon pain) and §5.2 for signals (fluoroquinolones and tendons, steroid injections near a tendon, statins and muscle or tendon pain, biotin and immunoassays).
  - **Drift may have no published answer.** Guidelines mostly don't say how far a value may move from a person's own baseline. Dropped 23 Dec 2026: no drift rule.
  - **Default, until rules are accepted:** the Issues page says that no safety rules are in force, so the absence of a banner isn't read as an all-clear (the Red flags section is simply hidden today).
- [x] **Panel names in follow-ups.** (built 21 Dec 2026, `feat/panel-names`; the drafts wait for you, below)
  - **Today:** a follow-up that names a panel ("repeat the lipid panel") matches no later document, because reports print the panel's tests, not its name, and `followups.TERMS` is empty. The brief's open loops (`brief._open_loops`) also leave out the scanner's suggestions, so a doctor reads an answered follow-up as open. The demo shows both.
  - **Decided 21 Dec 2026, the owner:** fill `TERMS`, which reverses the 10 Dec 2026 decision to leave it empty. Which tests a panel covers is medical: an agent drafts each panel (lipid, CBC, basic and comprehensive metabolic, liver, thyroid) as LOINC codes with a source, and the owner accepts it before it counts.
  - **Build:** a match on a panel says how much of it the later document holds ("1 of 4 tests"), so one LDL result never reads as a whole lipid panel. The brief prints "a later report may answer this", with its date and that count, beside the open loop. A result with no LOINC code can't be counted by code, so the panel also needs its tests' printed names, or the count says some results have no code yet, never a plain "0 of 4".
  - **Unchanged:** the scanner only suggests, and only the owner closes a follow-up.
  - **Built:** seven drafts (`panel_drafts.py`), each with its sources; the Panel names page (`/panels`, beside Set ranges) to accept, change, decline or withdraw one; the count on Trends and in the brief. One decision counts for both people, because what a panel contains doesn't depend on the person. `followups.TERMS` is gone: accepted panels take its place.
  - [ ] **An uncoded urine result can count as a blood test** (technical, 21 Dec 2026). A result with no code counts by its printed name, and only a printed specimen says it was urine. So a urinalysis whose "Glucose" has neither code nor specimen can read as "basic metabolic panel: 1 of 8 tests". It is only a suggestion, shown with its count; a code confirmed on the LOINC map settles it.
  - [ ] **A semen analysis panel** (23 Dec 2026, `feat/semen-analysis`). "Repeat semen analysis" matches no later report yet. Not drafted: `panels.count` leaves every result printed as semen out of "some results have no code yet", so a report with no codes would read "none of its tests"; a panel needs to say its specimen first. The LOINC panels also disagree on the tests (13361-1 lists no sperm count or motility), so which ones count is the owner's.
  - [ ] **For the owner to accept, on Panel names** (medical; nothing counts until then). Each can be accepted as written or with your own ticks:
    1. **Lipid panel:** total cholesterol, HDL, triglycerides and LDL (4). The US billing definition leaves LDL out; untick it for 3.
    2. **CBC:** nine tests, RDW included and MPV off; sources differ on both.
    3. **CBC with differential:** the same nine; the differential lines are conditional and never count as missing.
    4. **Basic metabolic panel:** eight tests; eGFR, the anion gap and the BUN ratio are off.
    5. **Comprehensive metabolic panel:** fourteen tests; the same three, globulin and the albumin/globulin ratio are off.
    6. **Liver panel:** seven tests, direct bilirubin and total protein included. A comprehensive metabolic panel counts as 6 of the 7.
    7. **Thyroid panel:** TSH and free T4. No source fixes what a thyroid panel is; tick what your doctors order.
    - Names with more than one meaning ("chem 7", "metabolic panel", "chemistry panel") and names no source uses ("TFT", "lipids") are listed but off; "LFT" and the thyroid names are on, marked ambiguous.
- [x] **"Ask my records".** Decided 23 Dec 2026, the owner: inside Claude Code, not on the page. Built (`feat/ask-records`): the `/ask-records` skill answers a plain question with facts from the records, each cited to its document, or says it wasn't found and how many documents haven't been read. It uses only `query` and `doc`, cleared since 6 Dec 2026, so nothing new is sent anywhere. It looks things up; it never diagnoses, interprets or advises.
  - Not built: a box on the page that sends scrubbed passages to Gemini (PLAN §4.6 clears Gemini for transcribing and structuring only), or one with a local model (the MedGemma item above).
  - [ ] **It has only been tested on synthetic data** (owner): try it once records are read in.
- [x] **One-line phone logging.** The quick note and the reminder are built; each has an owner step below.
  - **Owner, now:** in this order (`docs/phone-form.md`, Quick note): update Diagnoser on every machine that imports, paste the new `Code.gs`, then add the `Quick note` choice and its section with the question `Your quick note` to each Form.
  - [ ] **Owner: turn the reminder on.** It is off until then. `docs/phone-form.md`, "Updating the script", steps 4 to 6 of the same list as the warning signs: add the `Reminders` file, set `REMINDERS` to whose starts count, run `testReminder`, and allow it to send mail. Section 5 there says who gets the mail when one account runs both Forms.

## From body scans (`feat/body-scan-measurements`, 23 Dec 2026)

The owner asked for body scans, then gut microbiome reports and imaging sizes, on 23 Dec 2026. The `measurements` table and the prompts cover all three.

- [ ] **Try one real DXA and one Bod Pod report** (owner). The layouts are assumed from public samples, and the checks against the page were only run on synthetic ones. Look at which rows Review marks wrongly, and at what Trends lists as not charted: a printed name missing from `body_scans.METRICS` is one line to add.
- [ ] **Fill in body scans verified before this** (owner). They hold no measurements. Correct, then Add a measurement, is free; reading one again is a paid call.
- [x] **Gut microbiome reports: a page of their own.** Done 23 Dec 2026 (`feat/microbiome-reports`, `microbiome.py`): `/trends/microbiome`, linked from Trends.
  - [ ] **Try one real microbiome report** (owner). The layouts are assumed, and only synthetic ones were read. Look at whether the lab's name is the document's facility: charts join only within one facility, and the prompt doesn't say to put the lab there rather than the clinic that ordered the test.
- [ ] **Weight from a scale or a watch beside a scan's** (technical). Trends charts only the weight a report prints; `biometrics_daily` stays on its own page.

## Next record types (owner's picks, 23 Dec 2026)

The owner chose the order: the rest of the lab tests first, then vital signs, vaccinations and procedures together, with one prompt change. Agents may see every procedure and reproductive hormone result (AGENTS.md, Privacy).

- [x] **The rest of the lab tests.** Done 23 Dec 2026 (`feat/more-lab-tests`, `lab_names.py`).
  - [ ] **Save the suggested codes** (owner). On the LOINC map page, then Update database.
  - [ ] **Left out** (technical): prolactin in mIU/L and AMH in pmol/L (the factor is the assay's convention), urine cells per high power field (mostly printed as a range).
- [x] **Codes for thyroid antibodies, troponin, BNP, common autoimmune antibodies and total IgE.** Done 23 Dec 2026 (`feat/lab-codes-home-glucose`, `lab_names.py`), each checked on NLM's LOINC search.
  - [ ] **Save the suggested codes** (owner). On the LOINC map page, then Update database.
  - [ ] **Left without a code** (technical), until a report has one:
    - TSI in IU/L or as an index: LOINC has one code for both (30567-2), its listed unit is an index, and the two don't compare. TSI as a percent of baseline has its own code.
    - TBII (thyrotropin binding inhibitory immunoglobulins): another assay than TRAb, printed in percent or units.
    - BNP and NT-proBNP in pmol/L: LOINC has codes of their own (47092-2, 33763-4), and no factor was added.
    - Troponin that doesn't say I or T, "Troponin I" in ng/L, a bare "proBNP", and whole-blood or rapid troponin and BNP tests.
    - TPO, thyroglobulin, rheumatoid factor and dsDNA antibodies in U/mL: U there is the assay's own unit. The same goes for "units", an index or CU for any antibody.
    - ANA without "titer" (positive or negative), an ANA titer whose name gives a pattern or a method, and dsDNA by Farr or Crithidia.
    - Anti-CCP for IgG and IgA together: LOINC names it only by immunoassay (57093-7).
    - Tissue transglutaminase IgG, and rheumatoid factor by class.
    - Total IgE in ng/mL: the factor to IU/mL is a convention.
- [x] **Codes for routine blood tests, drug levels, tumor markers and common allergens.** Done 23 Dec 2026 (`feat/routine-lab-suggestions`, `lab_names.py`), each checked on NLM's LOINC search.
  - [ ] **Save the suggested codes** (owner). On the LOINC map page, then Update database.
  - [ ] **Blood panels printed with a urinalysis get no suggested code** (technical). One sign of urine rules out every result with no specimen in that document, so a yearly check-up or a cumulative export with one urinalysis still needs those codes by hand. Judging by page, panel or collection day would reach more, but needs the reader to record the panel heading.
  - [ ] **Signs of urine the no-specimen code can't see** (technical, minor). A urine row the owner dropped, and held rows of the tables kept from agents on a pregnancy document, aren't counted in `documents.held_rows`, so a saved `(none)` code can still reach that report's results with no specimen. `held_withheld` has the second count, but using it would give agents the hint in the next item; decide the two together. The dropped row needs `rebuild.py`.
  - [ ] **A missing no-specimen code can hint at a withheld row** (technical, privacy, minor; found by reading, not reproduced). `lab_names.other_samples` counts cultures, susceptibilities and measurements that are withheld from agents, so on a pregnancy document a result with no specimen can lose its `(none)` code, or `map propose --no-specimen` can refuse, with nothing visible to explain it. It shows no value or date. Leaving withheld rows out isn't enough, since the blood code would then reach that result.
  - [ ] **Wording around no-specimen codes** (technical, minor). The refusal and help of `map propose --no-specimen` name only urine or another sample, not rows held for review or a WBC in /uL. A blood unit the unit table doesn't know ("mg/dL (calc)") also counts as another sample, which is safe but makes the page's reason inexact.
  - [ ] **Left without a code** (technical), until a report has one: TSH "3rd generation" (LOINC goes by detection limit), "modified" Westergren, fasting insulin (27873-9), ammonia in ug/dL, CEA and AFP in IU/mL, race-split eGFR, MPV, immature granulocytes, anion gap, transferrin and UIBC, whole-blood chemistry, drug levels by method or hours after the dose, other allergens and allergen components, "Birch IgE" and "Egg IgE" with no allergen code.
- [ ] **Vital signs, vaccinations and procedures.** Stored, read, searched and shown to agents since 23 Dec 2026 (`feat/vitals-vaccines-procedures`).
  - [ ] **Fill in documents verified before this** (owner). They hold none of these rows. Correct, then add a row, is free; reading one again is a paid call.
  - [ ] **What a FHIR import leaves out** (technical). A dose marked `not-done` is skipped and counted, as a refuted condition is, so a refusal in FHIR isn't listed as not given. A vital sign's LOINC code isn't kept, since `measurements` has no column for one. Bundles imported before `fhir-import-3` keep their vital signs as lab results and hold no vaccinations or procedures.
- [x] **Which record types come next** (owner, scope; asked and decided 23 Dec 2026): option 1, family history and the numbers of heart, lung, sleep, nerve, hearing and eye tests, in one prompt change. A relative is stored by relation only, never by name. Scored questionnaires and cultures were left for later, and the owner asked for them the same day (next entry).
  - [ ] **Fill in documents verified before this** (owner). They hold no family history and no test numbers of the new kinds. Correct, then add a row, is free; reading one again is a paid call.
  - [ ] **A name in an illness or a detail can't be caught** (technical). The relation lets through relation words only, but a relative's name typed or read into the illness or the detail is masked only when the identities file lists it or the FHIR resource itself gives it. The prompt says to leave it out, and Review shows both before saving; a FHIR import has no review.
  - Allergy blood tests, and the antibodies not listed above, are kept as lab results; they only lack suggested codes.
- [x] **Less common tests** (owner, scope; asked 23 Dec 2026), in one prompt change, built in `feat/less-common-tests`: EEG, allergy skin tests, and bladder, gut and balance tests. PLAN.md (`measurements`) says where breath tests, a post-void residual and the conclusions go.
  - [ ] **Fill in documents verified before this** (owner). They hold none of these rows, and one may be there as a lab result or as kind "other". Correct, then add a row, is free; reading one again is a paid call.
  - [x] **Should a positive skin test be brought up as a possible allergy?** (owner, medical). Decided 26 Dec 2026 (the owner) and built in `feat/positive-skin-tests` (`skin_tests.py`): the brief, the large-print card and Briefs list "Positive skin tests, not confirmed allergies", each allergen once with its latest date, apart from the allergies. Only rows whose value text or flag is "positive", "pos" or a lone "+" count; controls, rows nobody checked and, for agents, withheld rows stay out. Briefs asks of each: add it to my allergy list, keep it as a test result only, or not sure yet, each with Undo, as events (`allergy_log`). An unanswered or "not sure" one stays among the texts beside "No known allergies"; "test result only" stops the asking, and the brief still prints the group, beside NKA too. Agents see the group as test results and none of the answers. Before: a test result only, never on the allergy list.
    - [ ] **A graded skin test isn't listed** (owner, medical). A row whose only result is a grade ("2+", "+++") or a wheal or flare size is left out of the group, since nothing works out positivity. It is still among the texts beside "No known allergies". Options: 1. leave it so (recommended: the app repeats the paper's words and judges nothing); 2. list a graded row too, with its grade as printed; 3. list every skin test row that isn't negative, with its value.
    - [ ] **The same question for an allergy blood test (IgE)** (owner, medical). A positive or flagged IgE is a lab result, and the abnormal labs may print it, but never under the positive skin tests or on the allergy list. Options: 1. leave it so (recommended until a real report shows how labs mark it); 2. list an IgE the lab flagged in the same group, renamed for both kinds of test.
    - [ ] **The group matches the allergy list by the whole name** (technical). "Cat" on the list doesn't keep "Cat hair" out of the group, so both can print. Exact names only, so nothing is hidden by a guess.
    - [ ] **A later negative skin test is not mentioned** (owner, medical). `skin_tests.from_cache` keeps only positive rows, so an allergen positive in an old test and negative in a later one still prints as positive with the old date, and nothing mentions the later negative. Options: 1. leave it, as the date shows; 2. print the later negative beside it; 3. leave the allergen out.
  - [ ] **Try one real report of each** (owner). The layouts are assumed, and only synthetic ones were read.
  - [ ] **What a FHIR import leaves out** (technical). These tests, like the heart, lung and other tests before them, stay lab results there: a FHIR category doesn't tell them apart safely.
  - [ ] **Words that date a birth** (technical). A document's test results are withheld from agents by a word list (`measurements._AFTER_BIRTH`), which can miss an unusual wording. Add one when it turns up.
  - [ ] **A value under the wrong time point or phase isn't flagged** (technical). In a table with the time points across the top, the checks see that a value stands on its name's row, not that it stands under its own column, as with a lung test's values before and after a bronchodilator. Review shows the section beside each value.
  - [ ] **The allergy flag beside a skin test can be wrong both ways** (technical). It misses a line such as "Allergy consult: cat hair 7 mm", and flags a real allergy when its clause also holds a "no" word. The flag asks for a look at the document before dropping anything.
- [x] **Scored questionnaires, and cultures with each antibiotic's result** (owner, scope; asked 23 Dec 2026), in one prompt change, built in `feat/questionnaires-cultures`. Scores, maximums and severities only as printed; each antibiotic names its own organism.
  - [ ] **Fill in documents verified before this** (owner). They hold no scores or cultures, and a culture may be there as a lab result. Correct, then add a row, is free; reading one again is a paid call.
  - [ ] **What a FHIR import leaves out** (technical). A survey observation counts only when its code or its name says it is a total score. An antibiotic counts only when the bundle ties it to one culture that names its organism; a `DiagnosticReport` that merely lists both isn't enough. Everything else of the two is skipped and counted, a total whose name holds a word such as "suicide" included, since that can't be told from one question's answer.
  - [ ] **A table of antibiotics with no S, I or R** (technical). Every number on such a row counts as a result, so a breakpoint printed beside the value is flagged as a result that wasn't read. On a poor page the flag can also ask for a second reading, which is a paid call. It errs on the safe side: the same flag catches a second organism's column.

## From notes and possible causes (PLAN §6.6, 24 Dec 2026)

The plan was agreed with Antigravity over agent-bridge on 24 Dec 2026. The owner's picks: who wrote each document is asked before it is sent; a personal one is previewed; a possible cause named in a note is kept apart from the facts, on the owner's page only; a suspected allergy goes on the allergy list, marked "not confirmed".

- [ ] **One paid run on made-up documents** (money; the owner starts it). No test can show how well the new prompt sorts a real reply. Read three or four invented documents (a journal, an AI chat with and without speaker marks, a clinic letter that says "rule out X") with the real model, and compare the rows with what each says.
- [ ] **The wording of the ideas and symptoms parts** (medical wording). "Ideas, not facts", "not confirmed", the Review marks and the note agents read beside symptoms (`evidence.SYMPTOMS_NOTE`, `OTHER_SYMPTOMS_NOTE`, `OTHER_ISSUES_NOTE`) are the agent's words. The owner reads them on the demo and changes what doesn't fit.
- [ ] **A word the wider masking takes out by mistake.** "took 2 Advil Cold Dr said ok" has the shape of a street address. A listed name that is also a month or a test name goes too: with a "May" on the list, "3 May 2025" loses its month, and Gemini can't read that date. The preview shows it, and the only way round it is to edit the file. Worth a fix if it happens often.

## From the first AI playtest round (`feat/ai-playtests`, 24 Dec 2026)

Five invented people in seven plays, up to three visits each over as much as 110 days (`docs/playtests/README.md`). Everyone finished, and the last five plays corrected every value the stand-in misread. The findings were checked in the app's pages, code or the pictures of the round, not by a real person; the wording is a proposal.

**The owner decided on 24 Dec 2026 that the findings need fixing.** An item marked owner still needs its choice made before it is built. The items on what the playtests miss and on installing were added after that.

- [ ] **What the brief shows** (owner, medical). Part built 25 Dec 2026 (`feat/brief-clarity`), as the owner approved that day:
  - [ ] **What the brief's allergy list still leaves out** (technical): an allergy that a paper only raises as a possibility (`ideas`, "Possible allergy"), and an allergy row held for review, which only the note at the foot counts among the held results. The check that papers changed since Update database goes by their names and times, so it misses a change to a paper that another computer made before that run and the sync brought after it.
  - [ ] **What the reminder before "No known allergies" can't show** (technical; the page says that the search can miss some): one read again after it named an allergy, whose first reading isn't kept; words a paper's reading left out; what a FHIR export says in a part the import doesn't read (a survey answer, a flag, a note beside a condition, a result or a medicine, a refuted allergy's note); and an allergy told with none of the usual words ("penicillin made me collapse", "do not give penicillin"). Also a procedure's note, the text of the resource itself and family history entered as "self" in a FHIR export; a second reading's doubts about a paper read automatically once its staging file is gone; and a drug-reaction code whose label has no allergy word (L27.0, T36.0X5A).
  - [ ] **A person who logs a rash or itch often is asked again after each entry** (technical), because each new mention ends what their "No known allergies" covers, and so does each new paper that mentions one. Routine clinic notes that mention a rash ("no rash or lesions") are the usual cause. One press answers all of them. Watch in the next playtest whether that is too many.
  - **A note with "NKDA" makes the page ask again, and stays that way** (technical). Skipping sentences that only deny an allergy was tried on 25 Dec 2026 and taken out: it let reactions slip past that use none of the searched words, such as "Allergies: NKDA. Penicillin causes severe nausea and vomiting." No rule about the text around a denial caught them all, so don't try it the same way again.
  - [ ] **An earlier "No known allergies" can come back** (technical, known limit): when a paper that waited in Review and named an allergy is dismissed, when an allergy's row is left out at the first check, or when it was dropped on a computer whose clock runs behind. Only a row dropped from a checked paper, or an allergy the person added, ends the answer for good.
  - [ ] **A partner with a specimen spelled in a way the app doesn't know is left out** (technical, known limit): `lab_partners._own_specimen` knows a short list of words for blood and urine, and a result left out this way isn't in the "not shown" count.
  - [ ] Trends lists a result with no range or flag beside it.
- [ ] **The playtests don't cover the whole way from download to follow-up visits.** The owner asked for playtests from first setup to long-term use, and then whether they cover downloading and doctor's notes. They don't. Missing:
  - [ ] **Download and install** (technical). The stories start with Diagnoser installed and pointed at the papers. The weekly `Setup guide` workflow shows that most of the guide's steps up to `inventory` run on a clean Windows machine, and clicks through the setup file there, not that a person can follow either. Give testers a clean, throwaway Windows machine and only what a new user gets, as a round of its own.
  - [ ] **Updating to a new version, and restoring a backup on a new computer** (technical). No story does either. Looked at 27 Dec 2026 (`fix/playtest-follow-ups`) and left open: restoring needs a new kind of world, which is more than a small change. Missing: (1) a first machine with confirmed papers, made through the app's own steps, that writes a backup with its key to the USB folder; (2) a second, empty machine for the visit, with the key on a slip or file the person can find, and `practice.py` letting the restore reach only the practice USB folder and a new papers folder; (3) a story whose visit starts there; (4) a measurement that counts what the restore brought back (papers, results, profiles) against the first machine. Updating to a new version has no story either: it needs a second build of the app to start on the old data.
- [x] **Installing needs a terminal.** The owner chose one setup file to double-click on 24 Dec 2026, over keeping PLAN §2 as it was or a full packaged app. Built as `Setup-Diagnoser.cmd`; the `Setup guide` workflow clicks through it on a clean Windows machine. Left over:
  - [ ] **No real person has used it** (technical). Windows' own warnings about an unsigned download, and the step that adds Microsoft's runtime with its permission window, aren't seen on GitHub's machine.
  - [ ] **The setup file can't put the data in Google Drive** (technical), which logging from a phone needs. The guide sends those people to the way by hand.

## v2 plan: accessibility and tiered trust (approved 24 Dec 2026)

Approved by the owner on 24 Dec 2026 (nothing built yet at approval time). Sequence: Step 1 (better checks, silent-error counter, and bundled synthetic test set, zero trust change), Step 2 (less work, same trust), Step 3 (switch on auto-read for digital lab PDFs once approved), Step 4 (AI connections).

- **Tiered trust (Section 3, approved 24 Dec 2026):** four per-row tiers — Confirmed, Imported, Auto-read, Needs a look. Digital lab PDFs only; auto-read ships switched off until Step 1's silent-error counter and bundled synthetic test set are reviewed with the owner.
- **Automatic clear test codes (approved 24 Dec 2026):** mark each `lab_names.py` code as clear or assumes-something; apply clear ones automatically per row in `rebuild` (not written to `loinc_map.json`, user entry wins, "Not this test" undo, no live NLM lookup). `map propose` still covers names outside the list.
- **AI connections (approved 24 Dec 2026):** users may choose a local AI (privacy) or a frontier AI (capability), sharing one set of scrubbed read and proposal tools. Nothing an AI does confirms anything, and the Gemini API remains transcription-only (PLAN §4.6).
- **Apple Health (re-confirmed 24 Dec 2026):** stays deferred.

Open checkpoints for v2:

- [ ] **Start Step 4 (AI connections) after v1 (`1.0.0`):** decided 24 Dec 2026 (owner): finish the v1 / playtest usability fixes first, then start Step 4 once v1 finishes.
- [ ] **Whether scans may ever be auto-read:** deferred until digital PDFs have proved themselves (separate later owner decision; PLAN §6 M1.3 holds for scans).
- [ ] **Mobile logging for non-technical users (after v1):** open question on simplifying Google Form + Apps Script setup (one-click template, setup by a helper, or revisiting PLAN §6.1's "nothing to host" and the native-app non-goal).

Bundled synthetic test set (`src/diagnoser/reading_testset.py`, `tests/test_reading_testset.py`):

- **Caught by Step 1 checks (0 false alarms on ground truth):** swapped AST/ALT (`value_from_other_row`), reference bound read as result (`value_is_ref_bound`), fabricated value (`value_not_on_row`), swapped date columns (`date_from_other_column`), missing numeric rows with printed ranges (`unread_result_row`), unprinted collection date (`collection_date_not_printed`), another profile's name without this profile's (`wrong_person`), and negated word-result misread (`value_not_on_row`).
- **Caught since 25 Dec 2026 (`feat/left-out-lines`, `checks-v3`), on digital PDFs only:** a printed line that looks like a result and matches no row (`line_left_out`: a row with no range, a result in words, a measurement, the right-hand test of a two-column line), and a range that differs from the printed one (`range_not_as_printed`). Review quotes the lines, and auto-read holds the whole report.
- **Still missed by the checks (`KNOWN_GAPS`, 9).** Auto-read holds a row with no range unless a qualified second reader agrees (connected in `feat/second-reader`: **Second model** on Setup, under Auto-read), and always holds a result in words and every row of a document with several possible dates. For the rest it relies on the reader having qualified:
  1. Missing: an earlier date's result in a multi-date table. On a scan, also every line without a printed range, and a misread range. On a digital page, a lone result in words, or a number with neither unit nor range, that stands outside the columns of the rows that were read.
  2. Left blank: the unit, the reference range, the collection date (the row then takes the document's date), and a printed H or L.
  3. Misread: a print date taken for the collection date (`candidate_dates` still flags the document), a date on a page that prints the day first, and a test name cut to part of itself.
  4. Added: a unit the row doesn't print, and a row returned twice.
- **Qualifying a reader is stricter than the checks:** `qualify_transcriber` passes a reader only when all 14 reports come back complete and as printed, so a mistake a check caught fails it too. It also compares what no check looks at: the laboratory, the document date, the specimen, and a measurement's setting, position and method.

## Findings on the merged v2 work (24 Dec 2026)

From Claude's first look at Steps 1 and 2 (#314 to #326), at `3e72b2c`. The owner asked for them to be written down and checked later, not fixed yet. At 22:31 on 24 Dec no branch, open PR or uncommitted worktree touched any of them; #327 was open and covers only start dates and questions for the doctor. By 23:05 Step 3 had begun on `feat/trust-storage-and-rebuild` (`168243f`), which fixes none of them and builds on the first.

**Before starting one:** look through the open PRs and branches for it, then add your branch name to its line here, so that Claude and Antigravity don't both build it.

Fixed on `fix/v2-review-step3` (25 Dec 2026), after Step 3 merged:

Smaller:

Left by the review (25 Dec 2026):

- [ ] **A restart with no date counts for days before the last course** (technical). A start with no date, or only a month or year, counts as possibly taken on every day it can mean, also days before the last stop, which the log rules out. So an old check-in can raise a red flag that isn't needed. Limiting it to the last stop was tried on 25 Dec 2026 and taken out: vague dates, dose changes and planned dates each found a way for the limit to hide a flag. A new try needs a comparison on random logs that shows it hides none.

From the first combined batch (25 Dec 2026):

- [ ] **Choose a second reading model and run the pair's reading test** (owner, a paid Gemini run). Setup, under Auto-read, takes the model's exact name. Until both models pass, results with no printed range wait in Review.
- [ ] **The estimate uses one price a page for both models** (money). `extract.PAGE_COST_USD` is the first model's rate. Set a rate for the second model once it is chosen.
- [ ] **The brief's count of held rows leaves out a pregnancy's** (owner, low). Agents read briefs, so its number can be lower than the one on Trends.
- [ ] **A few separators still hide a split address or name from the mask** (technical, minor): an HTML comment between its words, or an address line ending in a full stop or semicolon the list doesn't have. In a clinic's document, so does a split address with a number and comma stuck to its front.
- [ ] **One line of hundreds of thousands of hyphens masks slowly** (technical, minor; older than this work). In a personal document the time grows with the square of the line's length: 0.3 s at 10,000 hyphens, over 118 s at 290,000.

From the second combined batch (25 Dec 2026):

- [ ] **Run the reading test again** (owner, a paid Gemini run). The date rules, the left-out lines and the check for a unit left out changed the checks (now `checks-v4`) and the test set, so no earlier pass counts and nothing is read automatically until a model passes.
- [ ] **An older Review tab doesn't write over a newer draft** (technical, low; from the review of findings 1 and 6). `review.drawn_from` covers the record and its maskings, not the draft. So a tab opened earlier, or on the other computer, that saves a draft replaces what was typed since. Save draft always could; "Open them all" and "Show doubtful rows only" save one too since 30 Dec 2026.
- [ ] **A report read automatically before its date order was recorded, whose staging file is gone, is never listed for a date check** (technical, low). Its verified file says neither the order nor how the dates were printed.
- [ ] **For such old reports, today's date is part of the evidence** (technical, low). The day they were first read wasn't kept, so which order is ruled out, and with it the held rows, can differ between two days' rebuilds of the same files (PLAN §4.4).
- [ ] **Labs verified before the date-order change need one more checked report** before their order is known (technical, low).
- [ ] **A row that needs the second model still waits after its report's date order is settled** (technical), because settling it never calls a model. So does any report that holds a second model's reply, even one the two agreed on.
- [ ] **An entry logged while an event file can't be opened may not fit once it opens** (technical, low). The Medications page and the phone import (`phone_queue._fits`) check a start, stop or dose change against the entries they can read. When the held file opens, the replay may skip that entry, and it shows only in the skipped count.
- [ ] **The Setup checklist doesn't say when event files can't be opened** (technical, low). It can show the medication list as not confirmed, or too few issues, until they open.
- [ ] **"Never taken" in the medication history is looser than the red flag's rule** (technical, low; the wording is the owner's). A course stopped on its first planned day, or for a side effect before its planned days, still reads "never taken" while its red flag shows.
- [ ] **A long text's parts when an older export can't be read** (technical). The page that shows a file's parts together shows none of them if one shared part's file is on a disconnected folder or changed since the scan. Each part's own check page still works. Skip such a part and say so, or read it from the newer file.
- [ ] **"New copy" on a part goes by its first 10 lines** (technical, low). In a diary whose entries all open with the same template, an unrelated new part can be marked as a new copy of an old one. It is only a warning. Compare more of the text.
- [ ] **Check that Edge doesn't offer to save a pasted backup key** (owner, a minute on Setup). The field is marked as a one-time code, but an automated browser can't show the offer.
- [ ] **Extract's first load after a restart is still slow with many long-text parts** (technical, low): about 4 to 6 seconds with 20 parts, then under half a second. Personal PDFs are masked again on every load, because only text files keep a result. A part shared by two copies of an export shows its place in the older file, so its number can differ from the list it was opened from.
- [ ] **A second computer that isn't updated gets no "newer version" warning** (technical, low). When one computer was updated and made new kinds of entries, such as an allergy settled for an imported file, the older version on the other one passes them over and says nothing. Only a file or a database with a newer layout is noticed.
- [ ] **`query` can't say that an allergy may be missing** (technical, low). When a health-record file that an older version imported is gone, or one of its allergies may be a line the person changed or dropped, the brief, Briefs and `context` (`allergies_unchecked`) say so. `query` reads tables only: it shows the recorded lines as `suspected`, and nothing about one that isn't there. A row in a readable table, or a note printed with a query on `allergies`, would do.
- [ ] **Try a restore from a USB disk and into a data folder in Google Drive** (technical). Crashes, locked files and unreadable folders were only simulated.
- [ ] **Take the fixed Pillow once there is one** (technical, low). An open alert says a crafted TIFF can crash a program that divides with `ImageMath`; 13.0.0 is the newest and has no fix. Nothing here or in the installed packages uses `ImageMath`.
- [ ] **A few layouts can still show a piece of a listed address or name in Review's list of lines that weren't read** (technical, low): one whose other parts are more than three printed rows away or on another page, one printed with a part missing or spelled otherwise than listed (a usual street abbreviation is known), a word cut without a hyphen where the text has fewer than four digits, the second half of a word cut with a hyphen when the text is listed only after the reading, and an unlisted phone number or street wrapped over two rows.

Still to check:

## From checking medicines and allergies against the paper (`fix/mark-medicine-misreads`, 26 Dec 2026)

Measured on invented papers read right: 3 marks on the 71 playtest papers (61 medicine lines), all on lines with no full match: "Avoid aspirin and ibuprofen", "Amoxicillin not given because of the penicillin allergy", and "first tablet 36 hours after the last ramipril". Such advice, naming a medicine the person doesn't take, is the usual extra mark. The same papers and the 26 scans among them that have medicines or allergies, all read right: 0 pages counted as not double-checked, and no allergy marked for a "no" on its line.

- [ ] **What the checks on medicines still miss** (technical), all in `medicine_lines.py`:
  - a page that prints two amounts, two times or both "started" and "stopped" beside one medicine: any of them passes ("2 capsules in the morning and 1 in the evening" read the other way round);
  - a unit nobody read ("Digoxin 125" for 125 mcg), a bare number without a unit that was dropped, and 14 or more tablets or capsules, which it takes for the size of the pack;
  - a weekday that was dropped, as a paper may print "M/W/F" (a wrong weekday is marked), and a dropped "CD" or another kind of release it doesn't know;
  - a stop said as "DC'd", "taken off", "finished" or "avoid";
  - on a line with several medicines, a second one that is no usual medicine's name and has no strength of its own ("Tylenol and Advil as needed");
  - two forms of one medicine on one line ("Metoprolol succinate 25 mg, metoprolol tartrate 50 mg"), one read with the other's strength: the line is quoted, but the row isn't marked;
  - (low) a wrong reason on a marked row: `whole` in `check_rows` accepts the form's word anywhere on a line that names the medicine. "Metoprolol tartrate 50 mg daily" with "Continue metoprolol and sumatriptan succinate.", read as "Metoprolol succinate 50 mg", gives the number reason instead of the name reason. The row is still marked and the true line is quoted. Likely cure, not tried: count a line only when the form follows this medicine's name;
  - in a table with a column for each time of day, two columns whose amounts were swapped, and a "twice daily" read where only two of three columns are filled is quoted as not saying which;
  - extra marks: a table with a column for each weekday (a warfarin plan), a "Last given" column, whose time is quoted, "1 AM, 1 PM" in a sentence (taken for the hours), and "Night" as a shift's heading over what was given;
  - "we chose doxycycline" where it was read as started, as "chose" isn't one of the words for it;
  - "how to take it" that is neither a number, a time nor "how often": by mouth, with food, before meals, a reason, a side of the body;
  - a misread allergy marks a row only when the line has a word such as "no" near it: otherwise the printed line is quoted when its name or its reaction wasn't read, apart from the lines named below. A misread severity shows nowhere, nor does an allergy taken back without such a word ("penicillin is fine now", "tolerated penicillin", "de-labelled", or German "keine Penicillinallergie" in one word);
  - **an allergy that wasn't read and gets no warning**, all with single spaces, as the line passes for a plain denial of one thing. The caution on every paper in Review is there for these (owner, 26 Dec 2026: both warnings go in, with that caution):
    - "Allergies: Penicillin Medications: None", also with Medication, Medicines or Drugs, and No (`_ONE_IN_WORDS` takes "penicillin medications" for one name);
    - "Allergies: Penicillin Reaction: None", also with Adverse reactions, Allergic reactions, Intolerance or Sensitivity (the fourth pattern of `_PLAIN_NO`);
    - "Sex: F. Allergies: Latex Smoker: No", for a name that is no usual medicine's (the `cut` branch of `_plain_no`);
    - "Allergies - Penicillin Smoker: No", with a dash after the heading;
    - "NKDA except Latex";
  - extra neutral marks on an allergy read right, as what the line means isn't worked out: "allergic to penicillin, which gave him a rash, and takes no antibiotics", "Penicillin - reaction not known", "do not give penicillin (allergic)", and single spaces between two things ("Allergies: Penicillin Smoker: No");
  - extra quotes for an allergy the paper denies in a sentence that says more or names two things: "has no allergy to penicillin and lives alone", "Not allergic to latex, penicillin or eggs", and "Latex", "No" in two cells of a table;
  - an allergy and its "no" in two cells ("Penicillin", "No") get no mark, as the second cell may be about something else;
  - a direction or a time on another line than its medicine is compared only in the layouts that `Page._layout` lists. Elsewhere the whole page counts as not double-checked, name and strength included, even when it was read right:
    - directions and medicines by turns that begin and end with a medicine, or with a direction, when the gaps between the lines don't tell which go together;
    - a pair split over two pages (both of them), and directions side by side with their medicines side by side below;
    - a direction for everything ("Take twice daily") over a list that has its own directions, or a sentence with a time right above such a list ("Two daily walks advised");
    - one direction for two medicines above it ("Take both once daily"), and "twice daily and once daily respectively";
    - a general line ("Take as directed") over a list with directions below whose last medicine has none: read one line off, nothing is marked and the page isn't counted as unchecked (read right, it is);
    - a list where every direction was read one line off, as it fits a list in the other order just as well, and now and then one where two directions were read the wrong way round;
  - "As needed:" over a line that has its own "how often" ("every 6 hours") gives an extra mark when the two are read together;
  - on a laboratory's report, under a heading such as "Allergens" or "Drugs" where one result was read, another line is quoted only when it holds a dose, so a result missed there shows only among the lines that may have been left out. Where no result was read, the lines are quoted and hold the report;
  - outside a list of medicines, a second medicine after a comma that isn't a usual one ("Lisinopril 10 mg, folic acid 10 mg");
  - "sensitive to latex", "latex: avoid" and other ways to say an allergy without that word or "reaction to", and a name of four words or more before "allergy";
  - on a scan, a name with one letter read otherwise passes as the local OCR's slip, unless both are usual medicines' names. A salt or a kind of release (tartrate, XL) that wasn't read is quoted only when it follows the name;
  - a combination read as one of its parts at the same strength ("Losartan HCTZ 50 mg" read as "Losartan 50 mg"), unless the other part is a usual medicine's full name;
  - in a letter's sentence, a second allergy after a longer aside ("allergic to penicillin. The same goes for latex"), and the other way round a short aside after "and" that isn't an allergy may be quoted;
  - a second allergy printed in brackets after one that was read, "Penicillin (latex)", unless it is a usual medicine's name;
  - a list that runs on to the next page has no heading there, so only a line with a strength or a usual medicine's name is quoted. The same goes for a bare brand name in a letter;
  - in a laboratory's report, or a text the person or an AI wrote, only what stands under a printed heading is quoted.
- [ ] **An older version that verifies a paper read by this one leaves the quoted lines in the staging file** (technical, low). This version drops their text on Verify (`review.verify`); an older one doesn't know `unread_medicines` and `allergy_lines`, and masking a text later skips a verified paper's staging file. It matters only while two computers run different versions.
- [ ] **No box on Review for a medicine or an allergy nobody read** (technical). Review says to add it under Medications or Briefs. A button beside the quoted line, as a result has, would keep its source.
- [ ] **Papers already waiting in Review get these marks only when they are read again** (technical, low). Checking them on opening needs the original file and, for a scan, the local OCR.
- [ ] **A text kept as a local note is not checked** (technical, low): nothing was read from it, so nothing says that it names a medicine.

## From the second AI playtest round (`fix/round-two-small`, 26 Dec 2026)

Invented people again, so each finding was checked in the code or the app first. The small ones are fixed on the branch; these are left.

- [ ] **A lab report kept as a note isn't counted as missing from the brief** (technical). The brief counts papers not read, not checked or not looked at. A report saved as a local note counts as read and checked, though its results are on no page until **Read results from this** is used. Counting those needs a rule for which notes are lab reports.
- [ ] **Two computers that both stopped a medicine before they synced** (technical, small). **Undo the stop** takes back the first of the two stops, and the medicine is current again though the other stop was logged too; or, when the other computer's earlier stop arrives after the undo, the medicine reads as stopped again. The page's list is right about what it shows, but doesn't say that there was a second stop. Fixing it means that the log keeps a stop it skipped, and the page asks which one holds.
- [ ] **`brief render`'s page count can follow your set-range verdicts** (technical, small). The set view's words, the "(lab: H)" mark and the new line counting results outside the set range alone change how much text a page holds, so the pages it prints, and the lab rows left after fitting, can differ with a pregnancy or menopause period. The agents' views don't. Options: 1. count the pages from the agents' version; 2. leave it, as the counts say nothing about a verdict by themselves.
- [ ] **A stop dated only "2026" and saved in January counts as within the last six months all year** (technical, low). `brief._stopped` goes by the typed year, not by the day it was saved.
- [ ] **An older version shows a "later" line as left when "Leave my list as it is" came first** (technical, rare). On a paper's medicines page, a line first settled with "Leave my list as it is" and then answered "I haven't started it yet" waits on this version. An older version skips the unknown choice and still reads the earlier "leave", so there it shows as settled. Found in the review of `fix/medicine-follow-ups`, 26 Dec 2026.
- [ ] **The test for how an older version reads "I haven't started it yet" runs the new code** (technical, tests). `test_an_older_version_reads_a_line_not_started_yet_as_waiting` takes `later` out of `CHOICES` on the new `_settle`, which still has its own branch for it. An older `_settle` does skip an unknown choice (checked by reading `main`), but the test would be stronger if it replayed with a copy of the older function. Found in the review of `fix/medicine-follow-ups`, 26 Dec 2026.
- [ ] **An older rough stop saved near midnight** (technical, rare). Entries from before `fix/cancelled-planned-medicine` hold no local day, so the day comes from the time zone of the computer that rebuilds: two computers in different zones could disagree on whether the first planned day counts.
- [ ] **A stop in August and a restart on its first day** (technical, small). With a stop dated only "2026-08" and a restart on 2026-08-01, there can't have been a break, yet the brief counts from the restart alone.
- [ ] **The records database counts a dose with no exact date from its planned range's first day** (technical), one dated only to a month or year too. The brief and Medications now say that the date isn't given. What reads `regimen_periods`, such as the timeline and an agent's `query`, sees the planned day, and nothing tells it that nobody gave it.

## From round six (`fix/round-six`, 26 Dec 2026)

- [ ] **A converted value can miss a set limit by a rounding error of the computer** (technical, small). 4.555 ukat/L is stored as 273.29999999999995 U/L, so a set range of "273.3 or more" judges it below. Trends then shows every digit, so the words and the number agree. The cure is to round `value_std` to about 12 digits when the database is made, which changes stored values.

## From the overnight AI playtest rounds (26 Dec 2026)

Invented people of many kinds, each asked what someone like them would need. What they found that is fixed is in `CHANGELOG.md`; these are left. A medical question carries no recommendation.

Safety, for the owner:

The brief, for the owner:

- [ ] **No doctor has read a brief from these rounds.** The AI sessions meant to play the doctor were refused. Recommend that a real doctor looks at an invented person's brief for two minutes. Decided 26 Dec 2026, the owner: arrange it. The owner finds the doctor.

Wanted by several testers, for the owner to pick from (scope):

- [x] **One large-print card** with tablets, conditions and allergies, and a big "Paper for the doctor" button on Home (the oldest testers asked for both). Decided 26 Dec 2026, the owner: build these two first of this list. Built: `/card` and the two buttons on Home.
  - [ ] **Home now has two big primary buttons** (Paper for the doctor, Add new papers). Check in the next playtest round that people pick the right one.
  - [ ] **A card long enough to run onto a second printed page** was never looked at (technical).
- [x] **A quicker way to check a pile of papers.** One tester had 14, checked one and gave up. 43 results are 43 blocks of boxes. Built: a result with no warning is two short lines on Review, and its boxes open with Change. Each paper is still checked and verified on its own.
  - [ ] **Check in the next playtest round** that people compare the lines with the paper, and don't only press Verify.
  - [ ] **Try Change with a screen reader** (technical). Pressing it hides the line that had the focus. In Edge's engine, Tab then goes to the first box.
- [x] **Delete a paper and everything made from it.** Built: Delete for good, under Recently dismissed on Review ([decisions 17 and 18](decisions/README.md)).
  - [ ] **A way back for a file deleted by mistake:** let the app read it again from the original. Today it is never offered again.
- [ ] **A diary by the clock** (a later step of the shared diaries, below), with meals, sleep, fever and how the tablets are working; clock times and half tablets that are more than typed words.
- [ ] **Reminders** on the right day, and a due date worked out from "in six months". Decided 1 Jan 2027, the owner (idea 21 of the playtest of that day, a new feature): build it as one button that makes a calendar file with the pill times and the dates when tests are due, for the calendar the person already uses. Ready to build:
  - **What an event is called.** 1. "Pills" or "Test due", with the names of medicines and tests only when the person ticks that (recommended: many calendars are kept online and show on a locked phone); 2. always the names. Decided 1 Jan 2027, the owner: option 1.
  - Either way, the page says before the file is made that a calendar may be online and that the file isn't locked (ARCHITECTURE 5.1).
  - The list holds how often a medicine is taken, not a clock time, so the person gives the times. A due date comes from a checked paper or from the person. The app never works out by itself that a test is due, because that is medical.
  - The file is a copy of that day, and the page says to make a new one when the list changes.
- [ ] **What a test means**, in plain words (medical).
- [ ] **Before and after:** one page of every result of two papers side by side, normal ones too; history by date.
- [ ] **For some people only:** a weekly pill list and who gave today's; daily weight with a warning (medical); an own target for a marker; many supplements at once, and cycles; waist, lifts and body scans in one view; week of pregnancy and pregnancy ranges (medical); the page in another language; PDFs with a password; when a pack runs out.

Technical, no owner decision needed:

- [ ] **A drafted panel or safety rule counts as "needs you" until it is accepted or declined** (technical). That is as designed, and may be why counts were still there months later. Check in the next round which counts stay, and whether people understand that declining clears them. Since 1 Jan 2027 a draft nobody answered is to be optional and not counted (finding 12 of the second playtest of 30 Dec 2026, below).

## From wrong papers and mistakes (`fix/wrong-person-and-undo`, 26 Dec 2026)

- [ ] **Papers read before the name check have none** (technical, small). Only those read from now on are compared with the name and birth date; an older paper with a relative's name says nothing, but is no longer read automatically once its date order is known. Papers with text of their own could be looked at again on this computer, at no cost, and listed once.
- [ ] **A scan is looked at only after it was sent** (technical). Reading its first page on this computer beforehand would name it in time, at some seconds a paper.
- [ ] **The name check needs a full name on the privacy list** (technical, small). With only a first name there, the birth date alone is compared. Setup could ask for the full name when a person is added.
- [ ] **A power cut between the two last writes of an undo** (technical, very small window) leaves the paper back in place without its event. The next move or undo writes one.
- [ ] **A paper that came in a health-record (FHIR) file can't be taken out on its own** (technical). The file is one person's as a whole; its rows can be dropped.
- [ ] **A medicine's planned dates and a corrected start date can't be taken back with "That was a mistake"** (technical, small). Each has its own form that sets them again.
- [ ] **A typed value isn't questioned on a scan whose reading was in doubt, or in a correction of one** (technical, known limit). There is no text to hold it against.

## From what comes after Verify (`feat/after-verify`, 26 Dec 2026)

For the owner. A medical question carries no recommendation.

Technical, no owner decision needed:

- [ ] **Marks in `measurements` rows aren't repeated**: gut bacteria, breath tests, lung function and bone density. The page of marked results says so.
- [ ] **One report filed twice, or a long text in parts, gives one line on Home per file**, each with its own count.

## From the shared diaries (`feat/diaries`, 26 Dec 2026)

The owner chose one shared base with the bowel and headache diaries first (option 1); the rules are in `docs/architecture/areas.md`. Later steps, in the agreed order, each a PR of its own:

- [ ] **One phone entry settled or changed on both computers before they sync** (rare): the first settlement stands, and a correction or removal of the other copy is ignored without a word. `diaries.replay` could look a skipped copy's id up as the one that stands, as `events.once_per_answer` does.
- [ ] **More diaries:** food and symptoms, cycle (its dates hidden from agents), baby kicks, and Parkinson's by the clock. Each should be a definition and nothing else; the wording of its questions is the owner's (medical).
- [ ] **Import from a spreadsheet or another app**, with clock times.
- [ ] **A diary the person makes**, with questions of their own.

## From the architecture document (`docs/architecture`, 27 Dec 2026)

`ARCHITECTURE.md` marks each place where the code doesn't meet a rule yet with *Today*. The plan was agreed with Antigravity over agent-bridge.

- [ ] **Stop finding a row by its place,** just before the owner's final import ([decision 19](decisions/README.md)): `rowkey.Resolver`, `rowdrop._fold` and `reconcile._answers` still apply an entry without a `row_key`. `rowdrop.dropped_by_position`, `review.decision_rows` and `untraced.count` handle such entries too.
- [ ] **A lab's name can pass for the person's own words about an allergy.** `auto_read_allowed` and `row_rejected` keep the lab's name (`lab_key`) and the model's, and `allergy_log._said` reads both, so a lab named "... Allergy ..." could hold back "No known allergies". Leave the two fields out in `_NOT_WORDS`, then move `auto_read_allowed` from `TAKEN_FOR_THEIRS` to `ONLY_A_KEY` in `tests/test_event_kinds.py`.
- [ ] **A copy of the records that anyone can open,** before 1.0 (ARCHITECTURE 1.6): a page for any browser, plus spreadsheets ([decision 20](decisions/README.md)). The words on the page need the owner's OK.
- [ ] **Two changes the agents' warning doesn't see** (ARCHITECTURE 4.4): a new inventory run, which changes only the counts of papers, and a switch of Auto-read, until the next update.

## From the playtest of 30 Dec 2026 (`docs/playtest-findings-1230`)

Twenty AI testers played invented people on a practice PC, on main at a12fee3, with a stand-in for the service that reads papers. Decided 30 Dec 2026, the owner: fix eight of the findings, which is done (`docs/owner/follow-ups-done.md`); the numbers are the report's. Each was checked in the code of main at 4e2b18a. The words in quotes are proposals.

Findings 9 to 22 of the report wait for the next playtest (owner, 30 Dec 2026). In this one no reading of a paper worked, because of a fault in the practice copy and not in the app, so nobody got past that step and some of them may change or disappear. That playtest is the one in the next section.

- [ ] **The button beside a refused person form empties it too** (found while building finding 5 of this playtest, which is done): `/setup/profiles` and `/setup/profiles/add` keep what was typed, but their buttons lead to `/setup#profiles` and `/setup#add-person`, which open Setup afresh. `_page(sent=…)` in `serve/setup.py` is the way the two forms above do it.
- [ ] **Some messages on Setup still say "raw root r1"** (found while building finding 10 of the second playtest): `path_labels` in `config.py` puts it where a message held the folder's path, and `backup.py`'s refusals name the folder that way. The command line and the logs keep the code; only the page should say the name.

## From the second playtest of 30 Dec 2026 (`docs/playtest-findings-1230-evening`)

Nineteen AI testers played invented people on a practice PC, on main at 966369b, with a stand-in for the service that reads papers. Papers could be read this time. The run ended early at its spending limit, and the owner chose not to finish it. Decided 30 Dec 2026, the owner: build these eighteen; the numbers are the report's. Finding 21 (the emergency notice only on Home) is a no, and the ideas 18 to 20 aren't answered yet. The code named here was looked up on main at 966369b. The words in quotes are proposals.

The smaller ones are left:

- [ ] **Share check says that it checks the program's code** (finding 4, Records & setup, 2 testers), and isn't listed where the program isn't a git copy, as with the one-file setup. There it can only fail.
- [ ] **Drafts of panel names, set ranges and safety rules that nobody answered are optional** (finding 12, Records & setup, 6 testers; finding 13 of the playtest of 1 Jan 2027, Records & setup and Home, 4 testers): marked so, with what stays off while they are unanswered, and not counted as pages that need the person. Still counted: a draft that changed since it was accepted, and blood draws that need a fasting mark (`serve/upkeep.py`). Ready to build.
  - **Safety rules too** (owner, 1 Jan 2027). This replaces the choice of 30 Dec 2026 to keep them counted, which was made because no red flag is raised until they are answered. So that a missing number never looks like an all-clear, Records & setup and Safety rules always show in plain words what is off, such as "Off: no red flags are checked", and for whom when people differ. Nothing applies until the person accepts it, as before ([decision 10](decisions/README.md)). The page suggests going through the rules with a clinician.
- [ ] **Only Setup's checklist is numbered** (finding 14, Setup, on the screen in 3 visits). The five headings below lose their numbers, and "in step 1 above" names the section instead.
- [ ] **A printed brief says where its cited pages are** (finding 15, Briefs, on the screen in 2 visits): in the saved PDF, not with this printout. The line that they "follow" stays in the PDF, where they do (`templates/brief.html`).
- [ ] **Set ranges puts the tests to decide first** (finding 16, Set ranges, on the screen in 1 visit), under a heading with their number: those in the person's records with no decision yet, or with a draft that changed since it was accepted. `serve/upkeep.py` picks them by the same rule and counts only the changed ones (finding 12). Then come the tests decided already, and the ones without results folded away. Build it with finding 12, which marks them as optional.
- [ ] **A paper moved to another person leaves a receipt** (finding 22, an idea from 1 visit): both people, what moved, and whether it counts yet.

From the review of finding 17:

- [ ] **Say when a checked paper couldn't be opened while counting diagnoses** (technical, low). `paper_diagnoses._records` skips a checked paper it can't open, for example while Drive holds it, so Home, the Issues page and the brief's line can count too few without saying so.

## From the playtest of 1 Jan 2027 (`docs/playtest-findings-0101`)

Sixteen AI testers played invented people on a practice PC, on main at 28c309c, with a stand-in for the service that reads papers, and ten visits checked earlier findings. The run ended early at its limit. Decided 1 Jan 2027, the owner: yes to the fourteen below; the numbers are the report's. Two of them extend entries above: finding 13 (drafts that nobody answered are optional, under the second playtest of 30 Dec 2026) and idea 21 (a calendar file, under Reminders in the overnight rounds). The code named here was looked up on main at 28c309c. The words in quotes are proposals.

Findings 1, 2, 3, 4, 6, 7, 9 and 14 came up for the first time, and the owner left them out for now: neither a yes nor a no. 18 was left out because the playtest kit's own date boxes may have caused it.

Still happens after an earlier fix:

- [ ] **Before the first look, New papers says that the folders haven't been looked at yet** (finding 23, New papers, 1 visit; finding 8 of the first playtest of 30 Dec 2026, above, was built for this). `setup_page.nothing_waiting` goes by whether the list file exists, and setting up puts an empty one there. `inventory.ever_scanned` tells the two apart. The heading doesn't say that nothing is ready to read before a look was made. Ready to build.

What the record and the brief say:

- [ ] **A medicine's strength shows once** (finding 5, Review and Medicines on this paper, 4 testers). The record keeps the name as the paper prints it. When the name ends in exactly the strength in the Dose box, the form for the list starts with the name alone, and the quoted line and "Is this right?" show the strength once. When the two differ, also after only one was corrected, nothing is taken out: the row is marked, and the page asks which is right ([decision 15](decisions/README.md)). See `paper_medicines.first_fill`; `contract.py` asks the reader for the name with its strength. Ready to build.
- [ ] **The brief says which results it leaves out** (finding 8, Briefs, 2 testers). Which normal results print stays as it is (`lab_partners.py`).
  - On the preview: while tests wait for the question about charts, it names them, says that related normal results may be missing until that is answered, and links to it.
  - On the sheet: one line under the lab table with the number of other checked results within the lab's printed range. Those with no range, or that the app can't judge, have their own lines there already and stay out of this number (`brief._unjudged`).
  - The words on the sheet, agreed by the owner on 1 Jan 2027: "Not listed: 6 other checked results within the lab's range.", with the real number. Ready to build.
- [ ] **The brief prints the latest check-in under each issue** (finding 11, Briefs, 1 tester): its day, its description and the warning signs that were ticked, also without a 0-10 rating. An older check-in with a ticked sign is printed with its day too. A box that wasn't ticked is never printed as a "no" ([decision 11](decisions/README.md)). It stays short, since the brief aims at one page, and says so when something is left out. Today `brief._issues` takes only the ratings. Ready to build. Which older ones print: 1. only the newest with a ticked sign; 2. every one with a ticked sign from the last months, a number the owner sets. Decided 1 Jan 2027, the owner: option 2, the last 3 months. The words, agreed by the owner on 1 Jan 2027 (the days, descriptions and numbers are examples):
  - The latest: "Latest check-in, 1 Jan 2027: tight or pressing. Warning signs ticked: Chest pain, tightness or discomfort."
  - The latest with nothing ticked: "Latest check-in, 1 Jan 2027: tight or pressing." It doesn't mention warning signs, because an empty box is not a "no".
  - An older one with a ticked sign, from the last 3 months: "Earlier, 12 Nov 2026: sharp. Warning signs ticked: Chest pain, tightness or discomfort."
  - When some don't fit: "+2 earlier check-ins with a ticked warning sign in the last 3 months, not shown."
  - When a check-in from the phone carries a tick that is none of the app's boxes (`signs_unread` in `issues.py`), it is never printed as one with nothing ticked: "Latest check-in, 1 Jan 2027: tight or pressing. Something was ticked on the phone that the app couldn't read; see Issues." An older one, from the last 3 months: "Earlier, 12 Nov 2026: sharp. Something was ticked on the phone that the app couldn't read; see Issues." With a warning sign ticked as well, both sentences print, the warning signs first, so that no sign is lost.
  - When an older one whose only tick the app couldn't read doesn't fit, it isn't counted as a ticked warning sign, because nobody knows that it was one. It gets its own line: "+1 earlier check-in with a tick from the phone that the app couldn't read, not shown; see Issues."

Questions people can answer:

- [ ] **The question about charts is asked in everyday words** (finding 12, Review and Trends, 4 testers), such as "Creatinine: was this a blood test?", with yes, no and not sure, and nothing chosen beforehand. When the paper doesn't say what was sampled, the question says so. The code, the long name and the method go behind "More detail". It follows finding 13 of the second playtest of 30 Dec 2026, which put the question right after Verify (`_chart_picks.html`, `lab_names.py`). Ready to build. What "not sure" does: 1. the test stays off the charts, and Trends says so and keeps the question (recommended: the app doesn't answer for the person); 2. it goes on the charts with a mark. Decided 1 Jan 2027, the owner: option 1.
- [ ] **On the pages of somebody the person looks after, questions use that person's name** (idea 20), as in "Does Alex take this now?" instead of "I take this now". Ready to build. How the app knows whose pages they are: 1. Setup asks once for each person "Are these your own records?", and until that is answered the words stay as they are (recommended: it also fits a carer who added only one person); 2. names for everybody as soon as there are two people. Decided 1 Jan 2027, the owner: option 1.

Setup and New papers:

- [ ] **Making a backup key checks that it was kept** (finding 10, Backup key, 1 tester), in two steps: the page shows the key, then hides it once the person says that it is saved, and asks for it back from that place. Until it is confirmed, "Show the key again" is there, and a wrong entry can be tried again without making a new key. The page says to paste it from the password manager or type it from the paper (`backup_key.html`, `serve/backup_page.py`). Ready to build.
- [ ] **The "before you send it" warning covers only papers that would be sent** (finding 15, New papers, on the screen in 1 visit). A paper kept on this computer keeps its "Look first" note, and the page says apart from the warning that it isn't sent, that it may still be somebody else's, and that its text becomes a note in this person's records unless the file is taken out of the folder (`setup_page.whose_doubts`, `setup_extract.html`). Ready to build.
- [ ] **New papers names the button that sends** (finding 16, New papers, on the screen in 2 visits): "Nothing is sent until you press Yes, read these papers". When that button isn't there, it says "Nothing is sent from this page yet"; when only "Send this paper again" is, it names that one (`setup_extract.html`). Ready to build.
- [ ] **With nobody added, Review says "Add a person first"** (finding 17, Review, on the screen in 1 visit), with a link to that place on Setup, instead of naming the Add new papers button. It then says only that nothing is waiting, not that every document is verified (`review_done.html`). Ready to build.

New, or taken away:

- [ ] **A one-page sheet for the family** (idea 19, a new feature): each checked result with its everyday name, the lab's range, the lab's own high or low mark, and questions for the doctor. It adds no judgement of its own. Ready to build:
  - **Which results:** 1. those of the papers the person picks (recommended: people wanted to hand over what one visit said); 2. the newest of every test. Decided 1 Jan 2027, the owner: option 1.
  - **Where the questions come from** (medical): 1. only what the person types; 2. also fixed questions, in words the owner agrees. Decided 1 Jan 2027, the owner: option 2. The words, agreed by the owner on 1 Jan 2027:
    - Under the results, only when the lab marked one high or low: "What could explain the results the lab marked high or low?" and "Does any of these need to be tested again, and when?"
    - At the bottom, always: "Is there anything here we should do something about now?" and "What should make us call you sooner?"
    - Below those, only when the person typed any: "Our own questions:" and then what they typed.
- [ ] **Everything saved counts at once, without "Update database"** (idea 22). Ready to build.
  - **It replaces an earlier decision.** [Decision 1](decisions/README.md) makes the files the record and the database a copy built from them, which is why the person is asked to update it. The owner's yes of 1 Jan 2027 replaces that decision as far as the updating is left to the person. The build adds an entry to `docs/decisions/` that says so, and takes the step out of ARCHITECTURE 1.2.
  - **What has to stay:** the files are still the record and the database can still be thrown away (ARCHITECTURE 4.1 and 4.2). The brief and the evidence for an AI still refuse when the database is behind (4.4), and an unexpected file or the encryption check can still stop an update (4.7, `gates.check_encryption`). The page then says what is wrong and what to do, and that the save itself is safe.
  - **What is left to do:** many saves update it already (`_auto_rebuild` in `serve/page_base.py`). Others still ask for the button, such as test codes, duplicates, dropped rows and a changed birth date, and so do imports and changes that another computer made. A way to try again stays for when an update failed, out of the ordinary path.

## From the architecture rollout (31 Dec 2026)

- [ ] **A setup-page test failed once and nobody knows why** (technical, small; #403): `test_setup_page.py::test_save_profiles_validates_birth_date_garmin_uniqueness_and_preserves_keys`, in one full `uv run pytest -n auto` run with the tool tests running beside it. It passed three times alone and in every full run since. The error text was not kept. If it fails again, save the output before rerunning.
- [ ] **A playtest test runs out of time in the full run** (technical, small, 1 Jan 2027): `test_playtest.py::test_the_sealed_copy_reads_papers_once_the_key_is_saved` failed in two full `uv run pytest -n auto` runs in a row on one computer, on a branch that changed only this file. The saved error of the second is a `TimeoutExpired`: the process that `_sealed` starts took longer than its 120 seconds. Alone the test passes each time. Find out what is slow in it under load before raising the limit.

## From splitting the four largest files (2 Jan 2027)

`serve/app.py`, `serve/setup.py`, `review.py` and `setup_page.py` were split by moving code only, so what the move showed waits here. All of it is technical.

- [ ] **Some date tests fail when a run crosses midnight** (small). They pass again on the next run. Seen in `test_planned_ranges.py`, `test_files_skipped.py`, `test_differential_record.py` and `test_medicine_entries.py`.
- [ ] **No test checks the practice copy's backup folder through the page** (small). `test_playtest.py` calls `setup_actions.backup_folder` itself. If the page took the function from somewhere else, testers could name a folder outside the practice copy and every test would still pass. Post the form in the sealed copy instead.
- [ ] **No test stops a masking halfway** (small). `test_papers_two_people.py` cuts other steps short at random, but its steps never mask a detail, so a stop in the middle of `mask_and_rescrub` isn't covered there.
- [ ] **Import from the new modules, not through the old names.** `review.py`, `setup_page.py`, `serve/setup.py` and `serve/app.py` still pass the moved names on. When the code under test takes a name from the module it lives in, a test that patches the old name changes nothing, and can pass without testing anything. New code and new patches name the module that holds the function; the old names can go as files are touched.
- [ ] **Five long functions were left whole,** because splitting them is a redesign, not a move: `setup_checklist.build_checklist` (356 lines), `setup_start_task` in `serve/setup_tasks.py` (265), `review_mask.mask_and_rescrub` (224), `review_screen.screen` (202) and `setup_page.page_model` (170). Split one only when a change to it needs that. The `router` functions of the page files can be longer (up to 451 lines in `serve/review_page.py`), but they only hold the routes of their page, each a function of its own.
- [ ] **The circular-import list catches a little less near the review code** ([#428](https://github.com/astevegreen/diagnoser/pull/428)). `CLOSES_A_CIRCLE` in `tests/test_import_direction.py` catches more new circles than before the split, but some imports that it used to refuse now pass, such as `review_words` importing `date_settle`. Cutting one of the listed imports for good makes it stronger again.
