# Rules for one part of the app

Rules that matter only when you work on that part. The rules for the whole app are in [ARCHITECTURE.md](../../ARCHITECTURE.md), and win if the two differ. These came from the original plan, which is now history.

- Modules are in `src/diagnoser/`, tests in `tests/`. The details are at the top of each module, so they aren't repeated here.
- When a change makes a line here untrue, change the line in the same pull request.

## The data folder and backups

`layout.py`, `backup.py`, `inventory.py`. Tests: `test_layout.py`, `test_backup.py`, `test_inventory.py`.

- **A person's own folders are read where they are.** Nothing in them is moved or renamed. A file is known by its hash, so a moved one is found again.
- **Diagnoser's folder never sits inside a person's own folder,** or the inventory would read Diagnoser's files as papers.
- **Paths are stored relative, with `/`, in one Unicode form (NFC).** Files from a Mac or an iPhone can spell the same name another way.
- **`inbox/` is only a drop zone.** An import moves what it takes to `imports/`, and the same file or phone answer dropped twice adds nothing.
- **A backup takes in the inbox first.** A file there that can't be imported goes in as it is, and that backup never looks like one where everything went in: Setup names the file and why, and Home and `doctor` warn. A file whose contents were imported and that only couldn't be moved out isn't counted ([decision 21](../decisions/README.md)). It refuses only when an import refuses as a whole, or a file can't be opened. It is encrypted. It leaves out the database and `refcache/`, which are made again, files the person excluded from the inventory, and this computer's own settings. Those last two aren't in it, so don't promise that it holds everything.

## Agents and the guard

`guard/`, `gates.py`, `agent_scrub.py`. Tests: `test_guard.py`, `test_gates.py`, `test_leaks.py`, `test_cli.py`.

- **The guard prevents accidents.** It isn't a security boundary: nothing on Windows confines an agent fully. So it has layers: deny rules, then hooks, then what the commands themselves refuse.
- **A command an agent can run prints** profile tokens, `doc_id`s, counts and cleaned data. It never prints a name, a file name or a path, and there is no switch that shows them. Full errors go to `.local/logs/`.
- **Before an agent reads health data on a computer,** the owner confirms on the page that training and telemetry are off for the agents' makers. Until then every such command refuses, the ones that only write included, since they read in order to check.
- **The rules are generated from each computer's settings,** so no path is in the code.
- **The hook for other folders stands alone.** `guard --apply-global` installs a copy of `guard/guard_hook.py` that holds the denied folders and runs under the system Python, so that file imports only the standard library. It is tried out before any setting names it, because a hook that can't run blocks every shell command.
- **For Antigravity the guard checks where a call works and what it runs,** never the text it writes, which may mention a protected folder.
- **Agents propose, and the owner confirms on the page.** This covers test codes, medicines, mapping files and questions.
- **The text of a paper that an AI wrote is kept from agents,** and such a paper can't be evidence for a possibility. Its guesses and its facts aren't told apart there.

## Cleaning names out

`scrub.py`, `textdoc.py`, `sending.py`, `sent_papers.py`. Tests: `test_scrub.py`, `test_sending.py`, `test_keep_here.py`, `test_sent_papers.py`.

- **What identifies the patient has no field to go in,** so it isn't stored with the results.
- **Free text is cleaned; a result isn't rewritten.** When a name is in a result's own fields, those fields are blanked and the row is flagged, so nobody reads a changed value as the printed one.
- **Everyone's listed names are removed from everyone's papers.** A paper of one person can name the other.
- **Names of clinics and clinicians, and exact dates, stay.** A clinician reading the brief needs them.
- **Saving checks again,** and refuses if a listed name is still there.

## Reading papers

`extract.py`, `checks.py`, `date_order.py`, `pictures.py`, `whose_paper.py`, `textdoc.py`. Tests: `test_extract.py`, `test_extract_text.py`, `test_pictures.py`, `test_whose_paper.py`.

- **A picture isn't a paper until the person says so.** A folder can hold a photo of skin, or of somebody. Its place, time and device are never sent or kept.
- **A date is copied as printed.** One order, day first or month first, is chosen for the whole paper on this computer, with the reason. Only a proved or confirmed order teaches a lab's order, never a guess.
- **A result drawn as a line in Review says everything its boxes hold,** and names each part that wasn't read, because Verify counts it as checked (`review_screen._line`).
- **A paper that seems to be somebody else's says so in Review,** and its results never count until the person has answered.
- **What Gemini is sent goes in the request itself,** with no web search and no stored copy: those keep the data for longer.
- **A long text is cut between turns, entries or headings,** and a part is named by its own words, so a longer copy keeps the parts already approved.
- **"Ruled out" in a paper rules nothing out.** The page offers it, and the person records it.

## Results and charts

`normalize.py`, `dedup.py`, `trends.py`, `measurements.py`, `test_numbers.py`, `vital_signs.py`, `microbiome.py`. Tests: `test_dedup.py`, `test_trends.py`, `test_vital_signs.py`, `test_microbiome.py`.

- **Both the printed value and the converted one are kept.** A sign such as `<` stays, and ranges are converted with their values.
- **The same draw from two papers counts once.** A copy that someone checked, or that was imported, comes before one nobody checked. Among those, the lab's own report comes first, then a portal file, then a mapped table, then everything else. The person's word beats the rule.
- **A lab test is one line for each LOINC code,** in one unit, whichever lab ran it.
- **Any other measurement is one line for each way of measuring.** Scans by different methods or of different body sites aren't joined, nor are readings from home and from a clinic, nor two labs' microbiome values.
- **A home glucose never joins the lab's.** It isn't judged by a set range either.
- **No test gets a range, a label or a total from the app's own head.** It shows what the paper prints, or a range the person accepted.
- **What can't be charted is listed,** with the reason.
- **A positive skin test is a result, never an allergy,** unless the paper or the person says so.
- **A relative's illness is never the person's own.** It is kept by relation only, with no name and no birth date.

## Ranges the person sets

`set_ranges.py`, `range_drafts.py`. Tests: `test_set_ranges.py`, `test_set_range_agents.py`.

- **A result is judged by today's accepted range, for the person as they were that day:** their age, sex, pregnancy, menopause and fasting then.
- **Something not known for the day gives "can't judge",** and says what is missing.
- **Changing a range judges older results again.** The printed view never changes.

## Medicines

`regimen.py`, `reconcile.py`, `medications.py`, `rxnorm.py`, `labels.py`. Tests: `test_regimen.py`, `test_reconcile.py`, `test_rxnorm.py`.

- **A new dose ends one period and starts another,** so the history stays.
- **Units and IU are different,** unless the person says that for one ingredient they are the same.
- **A difference between a paper and the list is a question.** Nothing on the list changes until the person answers.
- **Little is known about how supplements interact.** Say that it is a gap, never "no interactions".

## Possible causes

`evidence.py`, `differential_record.py`, `redflags.py`, and the `/differential` skill. Tests: `test_evidence.py`, `test_differential_record.py`, `test_differentials.py`.

- **A run stops when the medication list is too old,** or while a warning for that problem is unanswered. Only the person can lift either.
- **Every medicine and supplement is looked at as a possible cause,** and the answer says that the label was shown only in part.
- **Each possibility has evidence for and against,** and every piece names its source. One without is refused.
- **What was ruled out is checked twice:** the agent is told, and the code checks what comes back. A match that isn't certain is shown as one, never dropped in silence.
- **An unanswered question is unknown,** never a no.
- **A run is saved as a file that never changes.** What the person decides about it goes in the log.

## Diaries

`diaries.py`, `diary_chart.py`, `diary_form.py`. Tests: `test_diaries.py`, `test_phone_diaries.py`.

- **A diary is a short definition, not code of its own.** Every diary gets the same form, list, corrections and chart.
- **"None that day" is an entry.** A blank day is "not recorded", never zero.
- **An entry keeps the words it was asked and answered in,** so it still says the same when the definition changes.
- **A diary records and counts, and judges nothing.** A warning about an answer is a medical rule of its own (ARCHITECTURE 2.5).

## The brief

`brief.py`, `brief_agent.py`. Tests: `test_brief.py`, `test_brief_nothing_cut.py`, `test_brief_agent.py`.

- **It aims at one page.** Current medicines and allergies always print in full, even when that takes another page.
- **Labs, medicines and allergies always have a section.** When one is empty, it says in words what is missing. Other empty sections are left out. The issues are the exception: with none listed, the section still prints while a checked paper names a diagnosis nobody has answered for, with the number of those and never what they are.
- **It is prepared by the patient,** says so, and says that it isn't medical advice.

## The phone Form

`phone.py`, `phone_queue.py`, `phone/Code.gs`, [phone-form.md](../phone-form.md). Tests: `test_phone.py`, `test_phone_signs.py`, `test_phone_queue.py`.

- **The Form can't show a warning.** It is worked out when the answer is imported, so the Form says where to get help at once.
- **Nothing ticked means nothing was said,** never "no".
- **An answer that can't be placed is held and shown,** never matched to the nearest one.
- **Each answer is checked against the email addresses allowed to log for that person.**
- **The Form's ids stay in the script's settings,** never in its source. Reminders name no medicine, problem or person.

## Files from watches and other apps

`sources.py`, `wearables.py`, `garmin.py`. Tests: `test_plan_gaps_sources.py`, `test_dedup.py`. The guide is [wearables.md](../wearables.md).

The first three are for a file read through a mapping. Garmin's export has its own importer, which skips and counts what it can't read.

- **A file is matched by its heading row,** never by its name. If none or several match, it waits.
- **A watch or tracker file is taken whole or not at all.** An unknown unit, an unreadable date or a value that isn't a number refuses it, with counts. In a lab's table, a value that isn't a number is kept as text and flagged.
- **Only the columns the mapping names are read.**
- **Two devices for one measure are never averaged.** The person picks the one that counts, and the other is kept.

## Left out of 1.0

A wish for one of these is new scope, so it is the owner's decision:

- **Platform:** a Mac version, a hosted or shared server, a phone app, and live sync with a watch.
- **Analysis:** risk scores and calculators, drift from a person's own baseline, watch data from the days before a blood test, noticing that a lab changed its method, and a full check of what interferes with a test or depletes a nutrient. Only the biotin rule is built.
- **AI on this computer,** which is planned for v2.
- **Registers:** radiation, screening, and a family-history graph.
- **Papers and sources:** a new-patient sheet, a comparison after a visit, copies of MedlinePlus or guidelines, SNOMED, blacking out names in a PDF, a fixed set of questions about every symptom (OLDCARTS), and the first README's full pipeline for removing names.
