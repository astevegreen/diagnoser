# Deploying the phone Form (owner)

This is the owner's job: it needs the owner's Google account. The source is `phone/Code.gs`, with `phone/Reminders.gs` as an optional second file; `diagnoser import` reads what it writes (PLAN §6.1). Nothing here puts an ID or an email address in the repo.

## 1. Make one Form per profile

There is one Form per profile (owner, 1 Dec 2026), so each person's Issue and Item dropdowns list only their own profile's titles. Make the first Form as below, then use **⋮ > Make a copy** for each other profile; the script fills each copy's dropdowns separately. To log for someone else, such as a spouse, use that person's Form.

1. In Google Forms, create a blank Form, for example "Diagnoser log (pa)".
2. **Settings > Responses:** turn on **Collect email addresses: Verified**. If your account offers it, also limit responses to named people.
3. Add these questions, with these exact titles (the script matches on the title):

   | Title | Type | Notes |
   |---|---|---|
   | What are you logging? | Multiple choice | `Check-in`, `New issue`, `Medication change`, `Confirm current list`, `Quick note`; "Go to section based on answer" |
   | **Check-in section** | | |
   | Issue | Dropdown | Filled by the script with the active issue titles, ends with `Other (type it)` |
   | Other issue (type it) | Short answer | the issue's title, when it isn't in the list |
   | How bad is it right now? (0–10) | Linear scale 0–10 | |
   | What does it feel like? (character) | Checkboxes, with **Other** on | The script fills the choices: this profile's own most used words from its active issues' check-ins (up to 8, any with an identifier left out), then the desktop chips of those issues' body systems |
   | Warning signs | Checkboxes, with **Other** off | not required. The script fills the choices and the help text: the desktop's own boxes. See **Warning signs** below |
   | Morning stiffness (minutes) | Short answer | `setup` makes it required, a whole number of minutes (owner, 1 Dec 2026); 0 if none, or if the issue isn't a joint or muscle one |
   | What seemed to trigger or worsen it? | Checkboxes, with **Other** on | The script fills the choices, as above |
   | What helped? | Short answer | |
   | What is harder to do? | Short answer | |
   | What did you try for it? | Short answer | |
   | Other notes | Paragraph | |

   | **New issue section** | | |
   | Issue | Short answer | required |
   | What is it about? | Multiple choice | The script fills the choices: the desktop's body systems |
   | Where exactly? | Short answer | e.g. left knee, upper belly |
   | When did it start? | Short answer | |
   | Notes | Paragraph | |
   | **Medication change section** | | |
   | Change | Multiple choice | `Start`, `Dose change`, `Stop` |
   | Item | Dropdown | Filled by the script, ends with `Other (type it)` |
   | Other item (type it) | Short answer | |
   | Dose amount | Short answer, number validation | |
   | Dose unit | Short answer | e.g. mg, IU |
   | Frequency | Dropdown | `Once a day`, `Twice a day`, `Three times a day`, `Four times a day`, `Every other day`, `Once a week`, `Every two weeks`, `Every four weeks`, `Once a month`, `As needed`, `Once` |
   | Date | Date | leave empty for today |
   | Reason | Short answer | why started, or why stopped |
   | Stopped because of a side effect | Multiple choice | `Yes`, `No` |
   | **Confirm current list section** | | |
   | Current list | Checkboxes | Filled by the script with the Form's profile's current items. Tick what is still taken; only ticked items are confirmed |
   | **Quick note section** | | |
   | Your quick note | Paragraph | required; one line such as "Knee 5/10 after stairs, took ibuprofen" |

   The Check-in questions are the desktop Check-in screen's own, in its order (`src/diagnoser/checkin_form.py`). A Form with the older titles (`Severity (0-10)`, `Character`, `Stiffness (minutes)`, `Triggers`, `What helped`, `Notes`) still imports; running `setup` again retitles those questions to the ones above.

4. Pin each person's own Form link to their phone's home screen (Android: Chrome menu > Add to Home screen; iOS: Safari share > Add to Home Screen).

## 2. Add the script

1. In the first Form, **⋮ > Apps Script**. Replace `Code.gs` with the repo's `phone/Code.gs`. This one script serves every profile's Form. (A copied Form brings a copy of the script along; leave the copy unused, or delete it.)
2. **Project Settings > Script properties:** add
   - `FORMS`: a JSON object of profile token to that profile's Form ID (from each edit URL, between `/d/` and `/edit`), such as `{"pa": "<id>", "pb": "<id>"}`. Delete the old `FORM_ID` property if it is there;
   - `PHONE_FOLDER_ID`: the Drive folder ID of `Diagnoser/inbox/phone`;
   - `INBOX_FOLDER_ID`: the Drive folder ID of `Diagnoser/inbox`.
   Check **Project Settings > Time zone** is yours: a Date left empty means the day there.
   For the optional check-in reminder, also add the file and the property in steps 4 and 5 of **Warning signs and the check-in reminder** below, and read section 5 first.
3. Run `setup` once from the editor and grant the permissions it asks for (Forms, Drive, triggers). Run it again after adding a Form to `FORMS`.
4. **Triggers:** for each trigger (one `onFormSubmit` per Form, and `refreshChoices`), set failure notifications to **Notify me immediately**.

### Updating the script

When `phone/Code.gs` changes in the repo, replace the script's code with it and save; the triggers keep running. `setup` need only run again when a Form is added, or when the change says so.

**Phase 3 (Dec 2026) says so:** run `setup` once after updating. It retitles each Form's check-in questions to the desktop's wording. Then, in each Form, change **What does it feel like? (character)** and **What seemed to trigger or worsen it?** to **Checkboxes** with **Other** on, and add **What is harder to do?** and **What did you try for it?** as short answers after **What helped?** (Apps Script can't change a question's type). The hourly `refreshChoices` fills the checkbox choices. Responses from an older script still import (without `local_date`, an empty Date is the UTC day).

**Body systems (Dec 2026):** replace the script's code, then in each Form's **New issue** section add **What is it about?** (Multiple choice; put any one placeholder choice in, the hourly `refreshChoices` replaces it) and **Where exactly?** (Short answer) after **Issue**. Run `setup` once, so the stiffness question's help says 0 is the answer for an issue that isn't a joint or muscle one. The history questions themselves are answered on the desktop Issues page, not on the phone. An issue reported without a body system checks in with the joint-and-tendon suggestions until one is picked on the Issues page.

**Quick note (Dec 2026):** a one-line choice. The page reads the line by plain rules on the PC, and it waits on **Phone queue** until you confirm it. Do these in order, or a note sent in between is refused:
1. Update Diagnoser on every machine that imports.
2. Replace the script's code and save it. `setup` need not run again.
3. In each Form, add a section named **Quick note** at the end, holding one question, **Your quick note** (Paragraph, required).
4. In each Form, add the choice `Quick note` to **What are you logging?** and point it at that section. Set the section before it to **Submit form**, so the other choices don't run on into it.

A Form without the question keeps working as it is.

**Warning signs and the check-in reminder (Dec 2026).** Two additions, done in one sitting:

- **Warning signs:** the check-in's warning-sign boxes, the same as on the Issues page, so a safety rule you accepted can read a check-in sent from the phone. The question is optional.
- **The check-in reminder (optional):** one mail, "Time for a quick check-in", 14 days after a medicine is started. Read section 5 first: it says who gets it and what it can't do. If you don't want it, skip steps 4, 5 and 6; nothing then asks for permission to send mail.

Do these in order, or a tick can be lost without a word:

1. Update Diagnoser on every machine that imports. An older version imports the check-in and leaves its ticks out, and writes no reminder days.
2. On one of them, press **Import inbox & Garmin** on Setup (or run `uv run diagnoser import`), so `inbox/form_choices.json` holds the boxes and the reminder days. Wait for Drive to sync.
3. In the Apps Script editor, replace the code in `Code.gs` with the repo's `phone/Code.gs` and save it. `setup` need not run again. An older script leaves out the answers to a question it doesn't know, and never sends the reminder.
4. **Reminder:** beside **Files**, press **+ > Script**, name it `Reminders`, replace what is in it with the repo's `phone/Reminders.gs`, and save. Go straight on to step 6, and send nothing from a Form until it is done: until Google has the new permission, it may hold back the rest of the script too. If someone did send an answer in between, check that it arrives on the page. If it doesn't, it is still in the Form's **Responses**: send it again.
5. **Reminder:** in **Project Settings > Script properties**, add `REMINDERS` with the profile token whose starts you want a mail for, such as `pa`. For both people, write `pa, pb`. Check that the time zone there is yours.
6. **Reminder:** back in the editor, pick `testReminder` in the function list and press **Run**. Google asks for permission again, this time with sending email as you; allow it. One "Time for a quick check-in" mail should arrive in your own mailbox within a few minutes. If it fails instead, the message says what is missing.
7. In each Form's **Check-in** section, after **What does it feel like? (character)**, add a question titled exactly `Warning signs`. Make it **Checkboxes**, leave **Required** and **Other** off, and put in any one placeholder choice.
8. In the Apps Script editor, pick `refreshChoices` and press **Run**, or wait up to an hour for its timer.
9. Open each Form. The question should now show the same boxes as a check-in on the Issues page, from "Chest pain, tightness or discomfort" to "Fever or chills", and a help text that starts "In an emergency, call your local emergency number now". If the placeholder is still there, the title isn't exactly `Warning signs`, or step 2 hasn't synced yet: fix that, then do step 8 again.
10. From each phone, send one check-in with one box ticked, for an issue on the list, and import it. On the Issues page it should say `ticked:` and the box's words. Then press **Remove** on it, which also takes away any banner it raised.

A Form without the question keeps working as it is, and so do responses sent before it was added: they say nothing about warning signs, not "none". A later paste of either file leaves `REMINDERS` as it is, so the reminder stays on or off.

**Diaries (Dec 2026).** A diary entry can be sent from the phone. The script adds the sections and questions itself, one section for each diary Diagnoser has. Read section 6 first: the answers stay with Google. Do these in order, or an entry sent in between is refused:

1. Update Diagnoser on every machine that imports. An older version quarantines a diary entry.
2. On one of them, press **Import inbox & Garmin** on Setup (or run `uv run diagnoser import`), so `inbox/form_choices.json` holds the diaries' questions. Wait for Drive to sync.
3. In the Apps Script editor, replace the code in `Code.gs` with the repo's `phone/Code.gs` and save it. `setup` need not run again.
4. In **Project Settings > Script properties**, add `DIARIES` with the profile token whose Form gets the diaries, such as `pa`. For both people, write `pa, pb`; ask the other person first.
5. Back in the editor, pick `addDiaries` in the function list and press **Run**. It adds the sections at the end of the Form and their choices, such as `Bowel diary`, to **What are you logging?**.
6. Open the Form and pick each diary once: its section should open, and end with **Submit**. Pick **Quick note** too: it should end with **Submit**, not go on to a diary. If it goes on, set that section to **Submit form** by hand.
7. Send one entry from the phone and import it. It should be on the **Diaries** page; press **Remove** on it if it was only a test.

If `addDiaries` stops with a message, put right what it says and run it again: it adds nothing twice. Run it again too when a later version adds a diary or changes a question. A diary you don't want can be deleted from the Form, section and choice; it comes back if you run `addDiaries` again. Don't change the diary questions' titles or choices: the import finds an answer by its question's title, and shows one it can't place beside the entry without counting it.

What an empty date or time means:

- **Bowel diary:** both empty means the moment you send it. A date alone means you don't know the time.
- **Headache diary:** an empty start date means today, and an empty start time means you don't know it. Leave the end empty if it isn't over; add it later with **Correct** on the Diaries page, as the phone can't change an entry.
- **A day with none:** tick the choice under **None that day?** and leave the rest empty but the date.

An entry that can't be saved as it was sent, such as one on a day you said had none, isn't lost: it waits at the top of the **Diaries** page with the reason, and **Phone queue** says so.

### Moving from the single Form

If you deployed the earlier single Form: make it the first profile's Form, delete its `Profile` question, rename `Stiffness` to `Stiffness (minutes)` and `Current list (<profile>)` to `Current list` (delete the other profiles' list questions), copy it for each other profile, then do step 2 again with `FORMS`. Run `uv run diagnoser import` before switching, so no response from the old Form waits in the inbox.

## 3. Say who may log for whom

In `private/profiles.toml` (owner only), each profile lists its verified `emails` and the profiles it `can_log_for`. To add someone else, such as a spouse, use **Setup > About each person > Add another person** on the page: it writes their emails and who may log for them. The second person logs for their own profile, and the owner for both. A response from any other email, or for a profile that email may not log for, is quarantined in `imports/phone/quarantine/` and writes nothing.

## 4. Warning signs from the phone

- **The Form can't warn you.** It only collects the answer. A safety rule reads the ticks when Diagnoser imports the check-in, which can be hours or days later, and until then nothing shows a banner or holds a differential. In an emergency, call your local emergency number now; don't wait for this page.
- **After the import** a check-in is read as if it had been logged on the Issues page: the same rules, banner and hold. That includes one whose issue isn't on the list yet: its banner shows at once, under "No issue", and moves to the issue when the check-in is attached to it.
- **A late import** is read by when it was sent. It is matched to the medicines in your log, and that includes one you log afterwards with an earlier date: when you add a medicine, start it again, or change its start date or planned dates, the rules that ask about it read your check-ins again. A rule you accepted after the check-in was sent reads it only if you chose to include earlier entries.
- **Nothing ticked** is stored as nothing said, never as a no. "No banner" doesn't mean all clear.
- **A choice that isn't one of the boxes**, such as the placeholder or one you typed into the Form yourself, is never guessed into a box, so no rule reads it. The import counts it, and the Issues page shows it with the check-in (beside the issue, if it is closed). Let the script fill the choices, and don't edit them.
- **Quick notes** have no boxes on the phone; tick them on the Phone queue page when you confirm the note.

## 5. The check-in reminder

It is off until you do steps 4 to 6 of **Warning signs and the check-in reminder** above.

- **What it says:** "Time for a quick check-in", as the subject and as the whole text. It names no medicine, issue, person or date.
- **Who gets it:** only the Google account that runs the script, the one that ran `setup`. The script asks Google for that address each time; there is nowhere to type another one.
- **Two people, one account:** one script serves both Forms, so it is one mailbox, whoever the start belongs to. With `REMINDERS` set to `pa, pb`, the mails for the other person's starts come to you too. They don't say whose they are, but you would know that one of you started something two weeks ago. The other person never gets a mail. Ask them before you add their token.
- **When:** on the 14th day after the start, once, between about 9 and 10 in the morning in the script's time zone, or later that day if Google's timer is late. Several starts due the same day make one mail.
- **What counts as a start:** anything put on the medication log, on the phone or on the Medications page, supplements and vitamins included: the script can't tell them apart before an import. A dose change isn't a start. Starting again after a stop is, and so is putting a wrong date right with a stop and a new start.
- **Planned dates** don't move the day: it is 14 days after the start date on the log, and adding or changing planned dates later sends no second mail. An item added with planned dates and no start date starts on its first planned day.
- **No mail** for a start known only by month or year, a 14th day already past when you log it, or a course stopped, or planned to end, by that day.
- **A start or stop typed on the page** reaches the script when Drive syncs. A stop sent from the phone counts once it is imported, or at once if the start hasn't been imported either. Until then a mail can still come for something you stopped.
- **If a mail fails** it isn't tried again, so that you never get two. Google mails you about the failed run, as for any trigger.
- **To turn it off,** delete the `REMINDERS` property. To take the ability to send mail out of the script as well, delete the `Reminders` file. The rest of the script carries on either way.

## 6. What the Form sends, and where it stays

Every answer goes to the Form's owner's Google account: the person's email address, the issue, the ratings, what was typed, any warning signs ticked and every diary entry sent from the phone. It stays in the Form's responses (and the response Sheet, if you linked one) until you delete it there, and as JSON in the data root's Drive folder. The choices on the Form also show anyone who can open it the profile's issue titles, item names and most used symptom words; the warning-sign boxes are the same for everyone, and say nothing about which rules you accepted. `inbox/form_choices.json` also holds, per profile, the days on which a reminder falls due, whether or not you turned it on: days only, 14 days after a start, with nothing about what was started. Names on your privacy list are masked in what Diagnoser stores from the answer, not in the Form, the Sheet or that JSON.

## 7. Check it

Submit one check-in from each phone, each on its own Form, wait for Drive to sync, then run `uv run diagnoser import`. It reports the responses imported, queued (an item it couldn't match, or a change that doesn't fit the medication log; the Phone queue page resolves these), quick notes waiting on the same page, already imported and quarantined. The JSON moves to `imports/phone/<yyyy-mm>/`.

If a trigger ever fails, download the response Sheet as CSV as the fallback and tell Claude; nothing is lost while the Form keeps the responses.
