# Diagnoser

Diagnoser helps you keep track of your own medical papers, and those of someone in your household, such as a spouse. It runs on your own Windows computer and opens as a page in Microsoft Edge.

## What it does for you

- **Reads your papers**: PDFs, scans, photos of pages, Word files and saved web pages. You check what it read against the original.
- **Charts lab results over time**, so you can see how a number has moved.
- **Keeps a list of your medicines and supplements**, current and past.
- **Keeps notes on problems you are following**, such as a sore knee: when it started and how it is today.
- **Makes a brief for a doctor's visit**: a short summary, on one page where it fits, with your own questions on it. Saved as a PDF, it also holds copies of the pages it cites from your papers.
- **Makes locked backups** that only your backup key opens.

## What it doesn't do

**It is not medical advice and not a medical device.** It organizes your records and lists things to discuss with a clinician. Nothing it shows or prints is a diagnosis. Reading papers can go wrong, so check what it read against the original. There is no warranty.

## Who it suits now

This is an early version (0.9.0) that friends and family are trying out. Expect rough edges, and keep your original papers.

- **Windows 11 only.**
- **Best with a helper for setup**, such as a relative who is comfortable with computers. There is a one-page [helper's checklist](docs/helper-guide.md).

## What the helper needs

- **The setup file:** download [Setup-Diagnoser.cmd](https://github.com/astevegreen/diagnoser/releases/download/windows-setup/Setup-Diagnoser.cmd) and double-click it. It needs no typed commands. About 3 GB of free space.
- **The [setup guide](docs/setup-windows.md):** read it first, above all section 3.
- **A reading service key, with billing.** Google's Gemini does the reading. You use your own Google account, key and bill, and accept Google's terms yourself; you must be 18 or over. Use a paid key: on the unpaid tier Google may use what you send to improve its products and people may read it. See [section 5](docs/setup-windows.md#5-your-own-gemini-key).
- **A backup key** and an external disk. Diagnoser makes the key on its page. **If you lose it, nobody can open your backups.**

## Where your papers go

In short: **PDFs, and any pictures you choose to have read, are sent to Google with the names on them.** Here is the whole list, word for word from [section 3 of the setup guide](docs/setup-windows.md#3-before-your-own-records) (the step numbers in it are that guide's):

> - Scanned and digital pages are sent to Google's Gemini as they are, names included, to be transcribed (step 5). Nothing is sent until you run `extract`, and a paper for which you press **Keep on this computer** on **New papers** isn't sent unless you change that later.
> - Pictures (photos and scan images) are sent the same way, names included, but only the ones you mark as documents on the **Inventory** page. Their hidden details, such as place and phone, are never sent.
> - Markdown and text notes, Word files and saved web pages go to Gemini too, with the names on your privacy list masked, unless you run `extract --text-as-note` (or tick that box on the page), which keeps them on this machine unless you later press **Read results from this** and confirm. Spreadsheets you have mapped stay local. Your own writing and AI chats are treated more carefully, PDFs included: you say on the **Extract** page who wrote each file, more personal details are masked, and nothing goes until you have looked at what would be sent and approved it. In a scan or a photo nothing can be masked.
> - The names of drugs, supplements and their ingredients go to public US reference services when you run `import --refs` or press **Look up medication names**, and after you save a medicine if you turn on automatic lookup on **Medications** (off by default). No person is named.
> - If you use an AI coding agent on this folder, whatever it reads goes to its maker. Step 6 limits that. When it searches for studies with `diagnoser literature`, the search terms (such as a condition, an ingredient or a test) go to PubMed, with no name or date.
> - Your data root holds transcripts, the log and the list of names to remove, as plain files. If you put it in Google Drive (step 4), Google stores them too, and phone entries (step 8), any ticked warning signs and diary entries included, pass through Google Forms and stay in the Form's responses.
> - Everything else stays on this machine.

On the page, the button **Yes, read these papers** does what `extract` does.

## Day to day

1. Open Diagnoser with the icon on the desktop.
2. Put new papers in your papers folder, then press **Add new papers** at the top of Home.
3. Check the list, then press **Yes, read these papers**. Before anything is sent, the page names each file and shows how many pages will go to Google and an estimate of the cost.
4. On **Review**, compare each document with what was read, correct it and press **Verify**.
5. Press **Update database** on Setup.
6. Before a visit, open **Briefs**, preview, and save as a PDF.
7. Press **Stop Diagnoser** at the bottom of Home when you are done. Back up after each session of reviewing.

## Telling us what went wrong or could be better

Tell the person who gave you Diagnoser, or [open an issue](https://github.com/astevegreen/diagnoser/issues/new) (needs a free GitHub account).

**Issues are public. Leave out health details.** Never attach your records, or a screenshot showing real results, names or dates. Say what you pressed, what you expected and what happened. To show a screen, use the tour (**Take the tour** on Home), which has invented people only. Read a log file before you share it: it can hold your Windows user name and folder names.

## Updating and removing

- **To update:** press **Stop Diagnoser**, then double-click the setup file again. Your papers, records and settings stay.
- **To remove:** delete the icons and the folder `%LOCALAPPDATA%\Programs\Diagnoser`. That removes only the program. Your health records stay until you also delete **Diagnoser data** (in your user folder) and `%LOCALAPPDATA%\Diagnoser`, and a saved Gemini key stays in Windows Credential Manager until you remove it there. Do all of that before you give the computer away.

If you set it up by hand instead, follow the [setup guide](docs/setup-windows.md), not these two steps.

## Licence

Free source code under the [AGPL-3.0 licence](LICENSE). You may use, change and pass it on; a version you pass on, or run for others over a network, must come with its source under the same licence.

## For developers

- [ARCHITECTURE.md](ARCHITECTURE.md): how it is meant to work, and what must stay true.
- [Decisions](docs/decisions/README.md): lasting choices, with their reasons.
- [Rules by area](docs/architecture/areas.md), and [what to check when you add something](docs/architecture/checklists.md).
- [AGENTS.md](AGENTS.md): rules for working on the code, privacy rules first.
- [CHANGELOG.md](CHANGELOG.md): what changed.
- Tests: `uv run pytest -n auto` and `node --test tools/`. They use synthetic data only.
