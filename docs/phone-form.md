# Deploying the phone Form (owner)

This is the owner's job: it needs the owner's Google account. The source is `phone/Code.gs`; `diagnoser import` reads what it writes (PLAN §6.1). Nothing here puts an ID or an email address in the repo.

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
   | Frequency | Dropdown | `Once a day`, `Twice a day`, `Three times a day`, `Four times a day`, `Every other day`, `Once a week`, `As needed`, `Once` |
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

### Moving from the single Form

If you deployed the earlier single Form: make it the first profile's Form, delete its `Profile` question, rename `Stiffness` to `Stiffness (minutes)` and `Current list (<profile>)` to `Current list` (delete the other profiles' list questions), copy it for each other profile, then do step 2 again with `FORMS`. Run `uv run diagnoser import` before switching, so no response from the old Form waits in the inbox.

## 3. Say who may log for whom

In `private/profiles.toml` (owner only), each profile lists its verified `emails` and the profiles it `can_log_for`. To add someone else, such as a spouse, use **Setup > Profile settings > Add another person** on the page: it writes their emails and who may log for them. The second person logs for their own profile, and the owner for both. A response from any other email, or for a profile that email may not log for, is quarantined in `imports/phone/quarantine/` and writes nothing.

## 4. Check it

Submit one check-in from each phone, each on its own Form, wait for Drive to sync, then run `uv run diagnoser import`. It reports the responses imported, queued (an item it couldn't match, or a change that doesn't fit the medication log; the Phone queue page resolves these), quick notes waiting on the same page, already imported and quarantined. The JSON moves to `imports/phone/<yyyy-mm>/`.

If a trigger ever fails, download the response Sheet as CSV as the fallback and tell Claude; nothing is lost while the Form keeps the responses.
