# Setting up Diagnoser on Windows

From a clean Windows 11 machine to the demo, then to your own records. Steps 1 and 2 need no account and no records; stop there if you only want a look.

**Personal use, not medical advice.** Diagnoser organizes your own records and lists possibilities to discuss with a clinician. It is not a medical device, and nothing it prints is a diagnosis. It is free source code that you run yourself, under the [AGPL-3.0 licence](../LICENSE): you may use, change and pass it on, and a version you pass on, or run for others over a network, must come with its source under the same licence. There is no warranty.

**Platforms.** Windows 11 only. macOS is untested: the page opens in Microsoft Edge, and the disk-encryption check, the desktop shortcut and the guard rules are written for Windows. Nothing has been tried on Linux either.

## The easy way: the setup file

One file sets Diagnoser up without typed commands. It does sections 1 and 4.1 to 4.2 below, and step 1 of section 6. It leaves out git, so it has no commit check and no share check: those are for people who work on the code or pass it on.

1. Download [Setup-Diagnoser.cmd](https://github.com/astevegreen/diagnoser/releases/download/windows-setup/Setup-Diagnoser.cmd). The link starts the download; [its page](https://github.com/astevegreen/diagnoser/releases/tag/windows-setup) has the same file. If the browser says this kind of file can be harmful, choose to keep it.
2. Double-click the file in your Downloads folder. Windows may warn that it doesn't know the publisher, because the file isn't signed. Go on only if you downloaded it with the link above.
3. Answer its one question: where your medical papers are. If you have no such folder yet, it makes one called **Medical papers** in your user folder and opens it at the end. It doesn't use Documents, because OneDrive often copies that to Microsoft.
4. Wait a few minutes while it downloads, with its window open. If Windows asks whether to allow a Microsoft component, choose **Yes**: reading PDFs needs it.
5. Open Diagnoser with the new icon on the desktop. Read section 3 before you add your own records; the **Setup** page then leads through the rest.

Good to know:

- **Where things go:** Diagnoser itself is in `%LOCALAPPDATA%\Programs\Diagnoser` and uses about 1.5 GB; have about 3 GB free when you start. What it writes about you is in two places: a folder called **Diagnoser data** in your user folder, and its database, with the page's own browser files, in `%LOCALAPPDATA%\Diagnoser`. Your papers stay where they are and are never changed.
- **To update:** press **Stop Diagnoser** on the page, close any Diagnoser commands window, then double-click the setup file again. Your papers, records and settings stay. If the new version can't be installed, the one you had is put back.
- **Backups:** make your backup key, run backups and restore one from the page: Setup, **Encrypted backup** (section 9). On a new computer, run the setup file first, then open Setup and press **Restore it** at the top of the checklist.
- **Typed commands:** a few rare jobs still need one, such as the next one. Open `Diagnoser commands.cmd` in the folder above and type the command there as this guide shows it.
- **Another folder of papers:** in that window, type `uv run diagnoser init "C:\Users\<you>\Diagnoser data" --records "C:\Users\<you>\More papers"`, then `uv run diagnoser guard --apply`.
- **To remove it:** delete the icons and `%LOCALAPPDATA%\Programs\Diagnoser`. That removes only the program. Your health records stay on the computer until you also delete **Diagnoser data** and `%LOCALAPPDATA%\Diagnoser`, and a saved Gemini key stays in Windows Credential Manager until you remove it there. Do all of that before you give the computer away.
- **Set it up by hand instead** if you want the data in Google Drive (needed for logging from a phone) or work on the code.

The rest of this guide is the way by hand. Type the commands in PowerShell, in the Diagnoser folder, exactly as shown. Every `diagnoser` command starts with `uv run`. `serve` keeps its window busy while the page is open: press **Stop Diagnoser** at the bottom of the page, or open a second PowerShell window in the folder, before the next command.

## 1. Install

1. Install [uv](https://docs.astral.sh/uv/), [git](https://git-scm.com/) and the Visual C++ runtime (the PDF and text readers need it; winget says so if you have it already), then close and reopen PowerShell:

   ```powershell
   winget install --id astral-sh.uv -e
   ```

   ```powershell
   winget install --id Git.Git -e
   ```

   ```powershell
   winget install --id Microsoft.VCRedist.2015+.x64 -e
   ```

   You don't install Python yourself: `uv` downloads Python 3.12 the first time it needs it.

2. Unpack the copy you were given into a folder of its own, such as `C:\Diagnoser`. Keep it out of OneDrive, Google Drive and other synced folders: it will hold this machine's settings.

3. Open PowerShell in that folder and make it a git checkout of its own. The guard's commit check and the share check need one:

   ```powershell
   git init
   ```

   ```powershell
   git add -A
   ```

   ```powershell
   git commit -m "Diagnoser as received"
   ```

   If git asks who you are, set `user.name` and `user.email` as it says, then commit again.

4. Install the packages (a few hundred MB, the local text reader included):

   ```powershell
   uv sync
   ```

## 2. The demo

```powershell
uv run diagnoser serve --fixtures
```

The page opens in Edge with invented people and records. Try the review screen, the trends, the medications and the issues. Nothing you do there is kept, and no real record is open. Press **Stop Diagnoser** at the bottom when you are done.

## 3. Before your own records

1. **Encrypt the disk.** Turn on BitLocker (Windows Pro) or Device Encryption (Windows Home), and keep the recovery key in a password manager. On a laptop Diagnoser refuses to read real data while it is off; on a desktop it warns.
2. **Ask everyone whose records you will add.** Each adult must agree, and everyone who can open the page sees every profile.
3. **Know where the data goes:**
   - Scanned and digital pages are sent to Google's Gemini as they are, names included, to be transcribed (step 5). Nothing is sent until you run `extract`, and a paper for which you press **Keep on this computer** on **New papers** isn't sent unless you change that later.
   - Pictures (photos and scan images) are sent the same way, names included, but only the ones you mark as documents on the **Inventory** page. Their hidden details, such as place and phone, are never sent.
   - Markdown and text notes, Word files and saved web pages go to Gemini too, with the names on your privacy list masked, unless you run `extract --text-as-note` (or tick that box on the page), which keeps them on this machine unless you later press **Read results from this** and confirm. Spreadsheets you have mapped stay local. Your own writing and AI chats are treated more carefully, PDFs included: you say on the **Extract** page who wrote each file, more personal details are masked, and nothing goes until you have looked at what would be sent and approved it. In a scan or a photo nothing can be masked.
   - The names of drugs, supplements and their ingredients go to public US reference services when you run `import --refs` or press **Look up medication names**, and after you save a medicine if you turn on automatic lookup on **Medications** (off by default). No person is named.
   - If you use an AI coding agent on this folder, whatever it reads goes to its maker. Step 6 limits that. When it searches for studies with `diagnoser literature`, the search terms (such as a condition, an ingredient or a test) go to PubMed, with no name or date.
   - Your data root holds transcripts, the log and the list of names to remove, as plain files. If you put it in Google Drive (step 4), Google stores them too, and phone entries (step 8), any ticked warning signs and diary entries included, pass through Google Forms and stay in the Form's responses.
   - Everything else stays on this machine.

## 4. Your data root and raw roots

The **data root** is one folder that holds everything Diagnoser writes. The **raw roots** are the folders where your PDFs already are; they are never changed. Neither may sit inside the other, or inside the Diagnoser folder.

1. Create the data root. It can be in a Google Drive folder, if you log from a phone or use two machines (set it to **Available offline**):

   ```powershell
   uv run diagnoser init "C:\Users\<you>\My Drive\Diagnoser"
   ```

   It also writes `.local\machine.toml` in the Diagnoser folder: this machine's settings, which git ignores.

2. Open `.local\machine.toml` in Notepad. It already has a `[raw_roots]` line: add your folders under it, one line each, with a short token. Don't add a second `[raw_roots]`. Keep the quotes single, so the backslashes work:

   ```toml
   r1 = 'C:\Users\<you>\My Drive\Medical'
   ```

   Check that `portable` is `true` on a laptop.

3. In the data root, open `private\profiles.toml`. The comments show every key. One person looks like this:

   ```toml
   [profiles.pa]
   display_name = "Your Name"
   birth_year = 1980
   sex = "female"
   raw_roots = ["r1"]
   emails = ["you@example.com"]
   can_log_for = ["pa"]
   ```

4. Open `private\identities.json` and list what must be removed from text: names and former names, record and insurance numbers, phones, addresses, emails. Diagnoser can only remove by name what is listed here:

   ```json
   {
     "version": 1,
     "profiles": {
       "pa": {
         "names": ["Your Name", "Your Former Name"],
         "identifiers": ["record or member number"],
         "phones": ["555-0100"],
         "addresses": ["1 Example Street"],
         "emails": ["you@example.com"]
       }
     }
   }
   ```

## 5. Your own Gemini key

You use your own Google account, key and bill, and you accept Google's terms yourself. Read the [Gemini API Additional Terms](https://ai.google.dev/gemini-api/terms) before you start.

- **Use a paid key.** On the unpaid tier Google may use what you send to improve its products, people may read it, and the terms tell you not to send sensitive or personal information.
- On the paid tier, what you send is not used for training, but it is logged for a limited time to detect abuse.
- The terms require the user to be 18 or over, and don't allow the API to be used to give medical advice. Diagnoser uses Gemini only to transcribe.

Create a key in [Google AI Studio](https://aistudio.google.com/) in a project with billing turned on, then store it:

```powershell
uv run diagnoser set-gemini-key
```

It asks for the key at a hidden prompt and keeps it in Windows Credential Manager, never in a file. If the machine is lost, revoke the key in AI Studio.

## 6. The guard and the agent settings

1. Do this even if you use no AI agent: it also stops a commit that would put records into git. See the rules, which keep agents' file tools out of your records, then apply them. Do it again after each change to `machine.toml`:

   ```powershell
   uv run diagnoser guard
   ```

   ```powershell
   uv run diagnoser guard --apply
   ```

   If you use Claude Code or Antigravity in other folders too, also run this. It puts a copy of the guard in `.config\diagnoser-guard` in your user folder, run by the Python installed on Windows, and adds it to both tools' own settings, which it backs up to `.local\guard\backup` first:

   ```powershell
   uv run diagnoser guard --apply-global
   ```

   To undo it, put the two backed-up settings files back before you delete `.config\diagnoser-guard`: while the settings name a missing file, Claude Code refuses every shell command. It does the same when that Python is updated to another folder or removed: run the command above again in PowerShell.

   The copy keeps its own list of your folders. After a change to them, on the page or in `machine.toml`, `uv run diagnoser guard --apply` brings it up to date, and `uv run diagnoser doctor` says when it is behind.

   If you use Antigravity, also set **Outside of folder file access policy** to **Always Deny**, and paste the rules from `.local\guard\antigravity-app-rules.txt` into the App.

2. If you use an agent, turn off its use of your data: Claude's model training (claude.ai, Settings, Data privacy controls) and Antigravity's **Enable Telemetry** (Settings, Account).
3. Confirm the settings on the page (`uv run diagnoser serve`, **AI tools and your records**; these are the **Agent data settings**). Until you do, the commands that agents read with refuse to run, and so does `brief` (step 7). If you use neither tool, tick both: there is nothing to turn off.

These are guardrails against accidents, not a security boundary.

## 7. Your own records

1. Check the setup. Fix every `fail` and read every `warn`. Without Antigravity, a `fail` on **Antigravity global hook** is expected:

   ```powershell
   uv run diagnoser doctor
   ```

2. Count and classify your files. Nothing leaves the machine:

   ```powershell
   uv run diagnoser inventory
   ```

3. Open the page. If a raw root mixes people, assign each file to its person under **Inventory**:

   ```powershell
   uv run diagnoser serve
   ```

   `uv run diagnoser shortcut` puts an icon for this on the desktop.

4. Transcribe **one** document first, by the `doc_id` the Inventory page shows. This is the step that sends pages to Google and costs money. Run `uv run diagnoser extract --probe` before it: it sends one synthetic page and says whether Gemini accepts your key and model, and how many tokens it used.

   ```powershell
   uv run diagnoser extract <doc_id>
   ```

   When one works, `uv run diagnoser extract --all` does the rest. It sends Markdown and text notes, Word files and saved web pages to Gemini as well, not only scans; text costs little, but it is sent. Add `--text-as-note` to keep them on this machine. Pictures wait until you mark them as documents under **Pictures** on the Inventory page.

5. On the page, **Review** shows each document beside what was read. Correct it and press Verify. Nothing from these pages counts until you do, unless you turn on **Auto-read** (step 12).
6. Build the cache that the trends and lists are drawn from. Run it again after each batch of reviews:

   ```powershell
   uv run diagnoser rebuild
   ```

7. Test mappings. Trends draw only tests that have a LOINC code. Common tests with a clear name, specimen and unit are matched automatically from the built-in list whenever you press **Update database** on Setup (or run `rebuild`); they are not written to `loinc_map.json`. Open **LOINC map** (under **Records & setup** in the sidebar) to handle any test without a clear match (or to override or press **Not this test** on an automatic match). **Save the suggested codes together** lists every code Diagnoser suggests, with what it assumes (a "Glucose" on a report that names no specimen is assumed to be blood, and its code reaches only results with no specimen recorded): untick any that isn't your test and press **Save the ticked codes**, which updates the database too. Choose the rest one at a time, then press **Update database** on Setup. Under **Codes you saved**, **Change** replaces a saved code or takes it out. With two machines, update Diagnoser on both before you save a code for "not recorded": an older version refuses the map. A test with no entry in the unit table stays out of the standard series.
8. Medications. On **Medications** (under Health in the sidebar), add each medicine and supplement under **Add an item**: its name, whether you take it now, and when it started and the dose if you know them. For one you no longer take, pick **No, I took it before**, open **Already stopped?** and give the first day you no longer took it, if you know it. **Past medications** keeps what you have stopped, with its dates. Then press **Confirm current list**: that says the list is right as of today, and the page asks again after 30 days. **Medications** says how many names are not looked up yet. Look them up with the **Look up medication names** button on Setup, or:

   ```powershell
   uv run diagnoser import --refs
   ```

   This sends only the names of drugs, supplements and their ingredients, as section 3 says. Each run looks up a limited number of names, so run it again while names are left. Then run `rebuild` again so the cache has them.
9. Issues and check-ins. On **Issues**, add each problem you want to follow under **Add an issue**: a title, where it is, and when it began. Answer its history questions once. Then use **Log a check-in** to record how it is today: slide the severity, tap a word or two, and press **Save check-in**. Check-ins from a phone (section 8) join the same list after `import`.
10. Optional: the Genome reports. Open `.local\machine.toml` in Notepad and replace the commented `genome_reports` line under `[paths]` with the path of the Genome project's reports folder, in single quotes as in section 4, then run `uv run diagnoser guard --apply` again (section 6). On the page's home, under each person's profile settings, enter the **Genome sample folder**: the folder's name only, inside the reports folder. Then:

   ```powershell
   uv run diagnoser import
   ```

   ```powershell
   uv run diagnoser rebuild
   ```

   **Genome** (under Health in the sidebar, for a person with Genome reports) lists each report as written. If a report doesn't match the documented columns, `import` says so and `backup` refuses until that is dealt with.
11. Optional: drop FHIR bundles or a Garmin export zip into the data root's `inbox\` folder, run `uv run diagnoser import`, then `rebuild` again. A FHIR import skips the review screen, so compare a sample of its rows with the source on the page's **Spot-check imported health records**. A Garmin export needs `garmin = true` under its person in `profiles.toml`. A FHIR bundle must carry a name or number listed in `identities.json`. What doesn't match stays in `inbox\`, the import log in the Diagnoser folder under `.local` says why, and `backup` takes it along as it is and warns that not everything was imported.
12. Optional: digital lab PDFs without the check in step 5. **Auto-read** on Setup is off until you turn it on, and three things are needed before a result counts without you. The reading model has passed the reading test (on Setup under **Auto-read**; it sends made-up reports, costs a little, and shows the cost first). You have reviewed a document from that lab before. And no check doubts the result. If you find one that is wrong, press **Wrong value**: that lab and model stop, everything they read goes back to Review, and Setup lists them with **Allow again**. If a later report shows that a lab prints its dates the other way round, or you change how dates are usually written, the reports whose month and day may be swapped come back to Review with the reason. Their results don't count until you verify them.

    A result with no printed range waits in Review even then, because no check can vouch for it. If you name a **Second model** in the same place, another Gemini model by the exact name Google lists (another version, preview or "latest" name of the first model doesn't count), a report with such a result goes to it as well, and the result counts without you only when both models read it alike. The whole report is sent a second time, so it costs more. The New papers page counts those pages in its estimate, at one price a page for both models. Both models have to pass the reading test first, which then sends the made-up reports to each. If the second model can't be reached, the result waits in Review as before. A result the two models read differently waits too, even one with a printed range. Review shows it among the rows that need a look, with what the second model read beside it; the first model's value stays in the box until you change it.
13. For a visit, make the brief as a PDF in `exports\` (a short summary, then copies of the pages it cites from your papers), then read it on the page before you hand it over:

   ```powershell
   uv run diagnoser brief render pa
   ```

## 8. Logging from a phone (optional)

You make your own Google Form and Apps Script, in your own account, from the source in `phone/Code.gs` (and `phone/Reminders.gs`, if you want a mail two weeks after starting a medicine). Follow [phone-form.md](phone-form.md). The data root has to be in Google Drive for this.

## 9. Back up

A backup is locked with a key that only you keep. **If you lose the key, nobody can open your backups, and there is no way to reset it.**

**On the page:** on Setup, under **Encrypted backup**, press **make your backup key**, then **Make my backup key**. The key is shown once. Copy it into a password manager, or write it on paper, then copy it back from there and tick the box. Diagnoser uses the key only when what you paste matches; otherwise it is thrown away and you make a new one. Write down the key's short name (its fingerprint) beside it.

**Or type it:**

```powershell
uv run diagnoser backup --new-key
```

The secret is shown once. Save it in the password manager, then paste it back at the hidden prompt. Diagnoser saves the key only when what you paste matches; a mismatch or a closed terminal saves nothing, and you run the command again for a new key.

The command also prints the key's fingerprint, four groups of four letters. Note it beside the secret: Diagnoser names your keys by it everywhere, and it gives nothing away.

If a key is already saved, the command stops and says so, because a second key doesn't replace the first: any one of the keys in use when a backup is made opens that backup, and backups made earlier still need their own secret. To add another on purpose:

```powershell
uv run diagnoser backup --new-key --add-key
```

```powershell
uv run diagnoser backup "E:\Diagnoser backups"
```

The folder must exist, on an external disk. On the page, **Check and save this folder** under Setup, Encrypted backup, says before any backup runs whether the folder is a safe place. Back up after each session of reviewing.

**On a second computer**, Home and Setup show a key you made on the first one as listed only in the shared backup file. This computer doesn't use it until you confirm it: compare the fingerprint with the one Setup shows on the first computer, then press **It is my key: use it here**. If you don't know the key, leave it.

### Check a backup

Now and then, and after making a new key, check that your secret key opens a backup. On Setup, under **Encrypted backup**, press **Restore a backup**, paste the backup's path and your key, and press **Only check it**. Diagnoser decrypts the archive and checks every file against the list of sizes and fingerprints stored in it. It changes nothing, and the key is forgotten at once.

From a terminal it is:

```powershell
uv run diagnoser backup --check "E:\Diagnoser backups\diagnoser-backup-2026-01-02-desktop.tar.age"
```

Paste the secret key at the hidden prompt; it prints the counts and the key's fingerprint, and writes nothing. If either says the archive couldn't be decrypted, try your other backup keys. If none opens it, the file may be damaged: copy it again, or make a new backup.

### Restore on the page

This works on a new computer once the setup file has run, and on one that already has records.

1. On Setup, under **Encrypted backup**, press **Restore a backup**. Plug in the backup disk, find the backup in File Explorer, right-click it, choose **Copy as path** and paste that.
2. Choose the backup, paste your backup key and press **Look inside this backup**. Diagnoser checks every file in it. Nothing changes yet, and the key isn't saved: it is forgotten after the restore, or after half an hour.
3. Compare what is on this computer with what is in the backup (counts and dates only).
4. If there are records here already, tick the box to set them aside. Diagnoser never deletes them or mixes them with the backup: it renames their folder to `Diagnoser data (set aside <date> <time>)`, next to the data folder, and stops using it. To get them back, open **Restore a backup** again: under **Go back to the records set aside**, choose the folder, press **See what would change**, then tick the box and press **Go back to these records**. Diagnoser swaps the two folders: the records in use become a set-aside folder of their own, so nothing is deleted, and you can go back again the same way. Anything you entered since the restore stays only in that folder; the page says how many files changed. Then press **Update database**.
5. Say whether to bring your papers back too, into a new folder, and press **Restore this backup**.

If it fails or you cancel, your records are as they were. If the computer turns off in the middle, open Diagnoser again: it undoes the restore, or finishes it if only the last step was left, and Home says which.

If you use the Antigravity app or its command line, run `uv run diagnoser guard --apply-global` afterwards, so that its rules cover the folder that was set aside.

### Restore by hand on a new machine

After a lost laptop, a dead disk or a lost Drive account: do §1, then restore before anything else (`restore` does what `init` does, so skip §4's `init`). Give a new, empty folder for the data root, and another one for the raw roots' files:

```powershell
uv run diagnoser restore "E:\Diagnoser backups\diagnoser-backup-2026-01-02-desktop.tar.age" "C:\Users\<you>\My Drive\Diagnoser" --originals-to "C:\Users\<you>\Medical"
```

Paste the secret key at the hidden prompt. Diagnoser checks the whole archive before it writes anything, then writes the data root's files into the data root and each raw root's files into a folder named by its token (`r1`, `r2`, ...) under the `--originals-to` folder. It never overwrites a file: a folder that already holds files is refused, unless you add `--into-existing`, and even then a file that is already there stops the restore before anything is written. If your raw roots are still there (in Drive, say), use `--skip-originals` instead of `--originals-to`.

The restore then makes the folders a backup leaves out, and writes `.local\machine.toml` if this machine has none, with the data root, the key you pasted and, with `--originals-to`, each raw root's restored folder. `machine.toml` isn't in the backup: it holds this machine's own folders, which are different on a new machine. Set again by hand what the old one had (§4):

- under `[raw_roots]`, any token the restore didn't fill in, with its folder (such as `r1 = 'C:\Users\<you>\Medical\r1'`): the originals after `--skip-originals`, and every token when the machine already had a `machine.toml`;
- `portable = true` on a laptop;
- any `[time_zones]` and `[inventory] exclude` lines.

Then run `uv run diagnoser guard --apply` (§6), `uv run diagnoser doctor` and `uv run diagnoser rebuild`. The page then shows what it showed before.

## 10. Passing the tool on

Share a `git archive` of your commit, never the folder itself: the folder holds your settings, and its history may hold more.

1. Commit your changes, then look for personal strings. The command prints only counts and commit hashes, and the page (**Share check**) shows where they are:

   ```powershell
   uv run diagnoser share-check
   ```

2. With no hard fail and no "Not checked" line left, and the review list read, make the copy:

   ```powershell
   git archive --format=zip -o "$HOME\Downloads\diagnoser.zip" HEAD
   ```

Whoever gets it uses their own key, their own Form and their own records, under the same licence. Get advice before sharing it beyond people you know.
