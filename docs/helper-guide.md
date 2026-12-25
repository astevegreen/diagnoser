# Helper's checklist

For the person setting Diagnoser up for a relative. It goes from the download to the first checked paper. The [setup guide](setup-windows.md) has the details.

## Before you start

- [ ] The computer runs Windows 11 and has about 3 GB free.
- [ ] Disk encryption is on (**Device Encryption** or **BitLocker**), and the recovery key is saved. On a laptop, Diagnoser won't read real records without it.
- [ ] Read [where the papers go](setup-windows.md#3-before-your-own-records) **with** your relative: PDFs, and pictures chosen for reading, go to Google with names on them. They must agree, and so must anyone else whose papers go in.
- [ ] They know that everyone who can open the page, you included, sees every person's records.
- [ ] A Google account for the reading key, with billing. Decide whose account and card: see [the key and Google's terms](setup-windows.md#5-your-own-gemini-key).

## Set up

- [ ] Download the file and double-click it, as [the easy way](setup-windows.md#the-easy-way-the-setup-file) says.
- [ ] When it asks for the papers folder, choose the folder they already have, or let it make **Medical papers** and put their papers in it.
- [ ] Open Diagnoser from the desktop icon and go to **Setup**. It lists the steps in order.
- [ ] Add the person: name and birth date.
- [ ] Fill in the privacy list: all their names (former ones too), record and insurance numbers, phones, addresses and emails. It masks these in text and Word files. It does **not** remove them from PDFs or pictures sent to Google.
- [ ] Create a paid key in [Google AI Studio](https://aistudio.google.com/) and save it under **AI reader key**.
- [ ] If neither of you uses Claude or Antigravity on this computer: on Home, open **This computer, encryption & status** and press **I don't use Claude or Antigravity**.

## The first paper

- [ ] On Home, press **Add new papers**. It looks in the papers folder and opens **New papers**, which asks for what it still needs.
- [ ] Say who wrote each file when asked. If it says a file needs a person, or a picture needs a look, press the button there and answer on **Inventory**. A photo is read only once you mark it as a document.
- [ ] Open **Read only some of them** and pick **3 files (test batch)**. Check the page count and the cost estimate, then press **Yes, read these papers**. This is the step that sends papers to Google and costs money.
- [ ] On **Review**, compare one paper with what was read, line by line: names of tests, numbers, units and dates. Correct it and press **Verify**.
- [ ] Press **Update database** on Setup. Look at **Trends**. If a test is missing from the charts, open **LOINC map** under **Records & setup**.
- [ ] Under **Encrypted backup** on Setup, make the backup key. Copy it into a password manager or write it on paper, then run a backup to an external disk.

## Show them on day one

Keep it to these. Let them press the buttons.

1. The desktop icon opens it, and **Stop Diagnoser** at the bottom of Home closes it.
2. **Take the tour** on Home: it uses invented people, so nothing can be spoiled.
3. Where new papers go: the papers folder. Then the big **Add new papers** button at the top of Home, which leads on to the reading and the checking.
4. **Review**: the paper on one side, what was read on the other. Nothing is certain until someone has checked it. Leave **Auto-read** off, so that each one is checked.
5. **Medications**: what they take now, then **Confirm current list**.
6. **Briefs**: the page to take to the next doctor.
7. It is not medical advice. A worry goes to their doctor, or to emergency services if it is urgent.
8. Where the backup key and the backup disk are kept, and who to call when something looks wrong. For feedback, follow [the README](../README.md#telling-us-what-went-wrong-or-could-be-better): no health details.
