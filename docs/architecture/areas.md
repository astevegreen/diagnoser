# Rules for one part of the app

Rules that matter only when you work on that part. The rules for the whole app are in [ARCHITECTURE.md](../../ARCHITECTURE.md), and win if the two differ. These came from the original plan, which is now history.

- Modules are in `src/diagnoser/`, tests in `tests/`. The details are at the top of each module, so they aren't repeated here.
- When a change makes a line here untrue, change the line in the same pull request.

## The data folder and backups

`layout.py`, `backup.py`, `inventory.py`. Tests: `test_layout.py`, `test_backup.py`, `test_inventory.py`.

- **A person's own folders are read where they are.** Nothing in them is moved or renamed. A file is known by its hash, so a moved one is found again.
- **Diagnoser's folder never sits inside a person's own folder,** or the inventory would read Diagnoser's files as papers.
- **Paths are stored relative, with `/`, in one Unicode form (NFC).** Files from a Mac or an iPhone can spell the same name another way.
- **`inbox/` is only a drop zone.** An import copies each file to `imports/` by its hash, then removes it, so the same file dropped twice adds nothing.
- **A backup takes in the inbox first,** and refuses while something there can't be imported. It is encrypted, and leaves out only what can be built or fetched again: the database and `refcache/`.

## Agents and the guard

`guard/`, `gates.py`, `agent_scrub.py`. Tests: `test_guard.py`, `test_gates.py`, `test_leaks.py`, `test_cli.py`.

- **The guard prevents accidents.** It isn't a security boundary: nothing on Windows confines an agent fully. So it has layers: deny rules, then hooks, then what the commands themselves refuse.
- **A command an agent can run prints** profile tokens, `doc_id`s, counts and cleaned data. It never prints a name, a file name or a path, and there is no switch that shows them. Full errors go to `.local/logs/`.
- **Before an agent reads health data on a computer,** the owner confirms on the page that training and telemetry are off for the agents' makers. Until then every such command refuses, the ones that only write included, since they read in order to check.
- **The rules are generated from each computer's settings,** so no path is in the code.
- **Agents propose, and the owner confirms on the page.** This covers test codes, medicines, mapping files and questions.

## Cleaning names out

`scrub.py`, `textdoc.py`, `sending.py`. Tests: `test_scrub.py`, `test_sending.py`.

- **What identifies the patient has no field to go in,** so it isn't stored with the results.
- **Only free text is cleaned.** Values, units, dates and ranges are never touched, since cleaning could change a result.
- **Everyone's listed names are removed from everyone's papers.** A paper of one person can name the other.
- **Names of clinics and clinicians, and exact dates, stay.** A clinician reading the brief needs them.
- **Saving checks again,** and refuses if a listed name is still there.

## Reading papers

`extract.py`, `checks.py`, `date_order.py`, `pictures.py`, `whose_paper.py`, `textdoc.py`. Tests: `test_extract.py`, `test_extract_text.py`, `test_pictures.py`, `test_whose_paper.py`.

- **A picture isn't a paper until the person says so.** A folder can hold a photo of skin, or of somebody. Its place, time and device are never sent or kept.
- **A date is copied as printed.** One order, day first or month first, is chosen for the whole paper on this computer, with the reason. Only a proved or confirmed order teaches a lab's order, never a guess.
- **A paper that seems to be somebody else's waits,** and is never read automatically.
- **A long text is cut between turns, entries or headings,** and a part is named by its own words, so a longer copy keeps the parts already approved.
- **"Ruled out" in a paper rules nothing out.** The page offers it, and the person records it.

## Results and charts

`normalize.py`, `dedup.py`, `trends.py`, `measurements.py`, `test_numbers.py`, `vital_signs.py`, `microbiome.py`. Tests: `test_dedup.py`, `test_trends.py`, `test_vital_signs.py`, `test_microbiome.py`.

- **Both the printed value and the converted one are kept.** A sign such as `<` stays, and ranges are converted with their values.
- **The same draw from two papers counts once.** The lab's own report comes first, then a portal file, then a mapped table, then everything else. The person's word beats the rule.
- **One line on a chart is one way of measuring.** Results by different methods, scanners, body sites or labs aren't joined, and neither are readings from home and from a clinic. When the paper doesn't say, the chart says so.
- **A home glucose never joins the lab's.** It isn't judged by a set range either.
- **No test gets a range, a label or a total from the app's own head.** It shows what the paper prints, or a range the person accepted.
- **What can't be charted is listed,** with the reason.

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
- **Labs, medicines and allergies always have a section.** When one is empty, it says in words what is missing. Other empty sections are left out.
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

- **A file is matched by its heading row,** never by its name. If none or several match, it waits.
- **The whole file is taken or none of it.** An unknown unit, an unreadable date or a value that isn't a number refuses it, with counts.
- **Only the columns the mapping names are read.**
- **Two devices for one measure are never averaged.** The person picks the one that counts, and the other is kept.

## Left out of 1.0

A wish for one of these is new scope, so it is the owner's decision: a Mac version, live sync with a watch, a hosted or shared server, a phone app, blacking out names in a PDF, risk scores and calculators, and a register of screening or radiation.
