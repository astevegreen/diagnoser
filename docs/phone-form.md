# Deploying the phone Form (owner)

This is the owner's job: it needs the owner's Google account. The source is `phone/Code.gs`; `diagnoser import` reads what it writes (PLAN §6.1). Nothing here puts an ID or an email address in the repo.

## 1. Make the Form

1. In Google Forms, create a blank Form, for example "Diagnoser log".
2. **Settings > Responses:** turn on **Collect email addresses: Verified**. If your account offers it, also limit responses to named people.
3. Add these questions, with these exact titles (the script matches on the title):

   | Title | Type | Notes |
   |---|---|---|
   | What are you logging? | Multiple choice | `Check-in`, `New issue`, `Medication change`, `Confirm current list`; "Go to section based on answer" |
   | Profile | Dropdown | Filled by the script; start with your profile tokens |
   | **Check-in section** | | |
   | Issue | Dropdown | Filled by the script with the active issue titles, ends with `Other (type it)` |
   | Other issue (type it) | Short answer | the issue's title, when it isn't in the list |
   | Severity (0-10) | Linear scale 0–10 | |
   | Character, Stiffness, Triggers, What helped, Notes | Short answer or paragraph | |
   | **New issue section** | | |
   | Issue | Short answer | required |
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
   | Current list (pa), Current list (pb), one per profile token | Checkboxes | Filled by the script with that profile's current items. Tick what is still taken; only ticked items are confirmed. Show each one only for its profile if you branch by profile, or leave all visible: import reads the one matching the chosen Profile |

4. Pin the Form's link to each phone's home screen (Android: Chrome menu > Add to Home screen; iOS: Safari share > Add to Home Screen).

## 2. Add the script

1. In the Form, **⋮ > Apps Script**. Replace `Code.gs` with the repo's `phone/Code.gs`.
2. **Project Settings > Script properties:** add
   - `FORM_ID`: the Form's ID (from its edit URL, between `/d/` and `/edit`);
   - `PHONE_FOLDER_ID`: the Drive folder ID of `Diagnoser/inbox/phone`;
   - `INBOX_FOLDER_ID`: the Drive folder ID of `Diagnoser/inbox`.
3. Run `setup` once from the editor and grant the permissions it asks for (Forms, Drive, triggers).
4. **Triggers:** for each of the two triggers, set failure notifications to **Notify me immediately**.

## 3. Say who may log for whom

In `private/profiles.toml` (owner only), each profile lists its verified `emails` and the profiles it `can_log_for`. The spouse logs for their own profile, and the owner for both. A response from any other email, or for a profile that email may not log for, is quarantined in `imports/phone/quarantine/` and writes nothing.

## 4. Check it

Submit one check-in from each phone, wait for Drive to sync, then run `uv run diagnoser import`. It reports the responses imported, queued (an item it couldn't match; the page that resolves these is still to come, see docs/follow-ups.md), already imported and quarantined. The JSON moves to `imports/phone/<yyyy-mm>/`.

If a trigger ever fails, download the response Sheet as CSV as the fallback and tell Claude; nothing is lost while the Form keeps the responses.
