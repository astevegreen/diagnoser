# Changelog

All notable changes to Diagnoser are listed here, in the style of [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

## [Unreleased]

- **One Add new papers button** at the top of Home and on Review. It looks in your papers folders, shows each new file by name and what would happen to it, and leads on to Review.
- **Review says when a printed line may have been left out.** On digital PDFs it lists lines that look like results but weren't read, and marks a result whose printed range differs from the one read. Scans and photos can't be checked this way.
- **Easier to read, in plainer words.** Pick Normal, Large or Extra large text beside Appearance. Many headings and messages now say what they mean instead of using technical words.
- **A new front page for families**, and a guide for whoever helps someone set Diagnoser up.
- **A report read automatically whose dates later come into doubt goes back to Review,** and its unchecked results stay out of Trends and briefs until someone checks the dates.
- **An evening entry keeps its own day.** On an evening west of UTC, Issues said "reported" with tomorrow's date, and some "accepted", "dismissed" and "withdrawn" days were a day off too. Only the display was wrong: what you saved is unchanged.
- **Doctor briefs say more about medicines and allergies:**
  - The brief lists every allergy in your records and every one you add under Allergies on **Briefs**, with its whole name and reaction, or says they aren't recorded. With many, it runs to another page. Each one is printed as its paper has it. Only entries that say exactly the same are one line, which says how many papers. A medicine or a condition that a paper records as an allergy is listed too, marked "(not confirmed)".
  - **Check the allergies if you imported a health-record (FHIR) file before this version.** After you update and press Update database, open **Briefs** and look under Allergies. An older version could leave out an allergy, a substance, a reaction or a note, and show one severity for several reactions, so that a severe one looked mild.
    - The page shows each allergy that differs, with the line recorded then beside what the file says. Press which one is right. Undo takes it back.
    - Until you choose, the brief prints what the file says, marked "(not confirmed)", and never the old severity as if it were certain. A line you corrected keeps your words, and one you dropped stays dropped.
    - When the file isn't there any more, the page says that its allergies couldn't be checked, and the brief says "Allergies: not confirmed. Please ask the patient." above the list until you have checked them yourself.
    - When Diagnoser can't tell whether an allergy in the file is one you changed or dropped, it asks, and doesn't print that allergy until you choose. The brief says "Allergies: not confirmed. Please ask the patient." above the list.
    - Briefs you saved earlier keep what they printed, and their page says so. Save a new one.
  - Importing a health-record file that is already in now says so, and where to look if its allergies need checking.
  - **Every medicine you take now is on the brief**, with its whole name, dose and how often. It used to stop at 10, and at 4 on a full page. The other sections give way first, and each says how many it leaves out; a brief that needs a second page anyway keeps them at their normal length.
  - **A medicine with planned dates still to come** has its own list, "Planned, not taken today", with its dose and next date. When its dose changed on a date you know only to the month, the brief shows the new dose alone.
  - **Some normal results print too:** those that go with an abnormal one, such as free T4 beside an abnormal TSH, and a B12 of 200 to 350 pg/mL or an A1c of 5.7 to 6.4%. Each says why it is there ("shown with TSH", "near a limit") and nothing about what it means.
  - **No allergies?** Say so under Allergies on **Briefs**, and the brief prints "NKA (patient's own answer, 25 Dec 2026)", with the day you answered. NKA is short for "no known allergies".
    - The page first shows every text in your records that may name an allergy, as a reminder. The search can miss some, so go by what you know.
    - If something new turns up that may name one, or a paper isn't in the database yet, the brief says "Allergies: not confirmed. Please ask the patient." until you answer again. The page marks what is new.
      - A new paper that mentions no allergy only holds the answer until it is read, checked and in the database. Then "NKA" prints again by itself.
      - The usual reason to be asked again is a routine clinic note that mentions a rash, even "no rash".
    - You can take the answer back, and adding an allergy ends it. A recorded allergy is always listed.
  - After an import, the preview says it is out of date and Save as PDF is refused, until you run Update database.
  - **Medicines you stopped in the last 6 months** are listed with the day you stopped.
  - **A dose change no longer looks like a new medicine.** The brief gives the day of this dose and since when you have been taking it, such as "28 Feb 2027; taking it since Apr 2024". For six months it also gives the dose before: "100 mcg once a day (before: 75 mcg once a day)". After a break, or when there may have been one, it gives the later start alone. A dose typed by mistake and put right for the same day is never given as one you took.
  - **Questions kept from an earlier visit** come with "Still want to ask these?", so an old question isn't printed without your say.
  - Update every computer: an older version doesn't know the allergies you add there, nor what you chose for an imported file.
  - When the database is from another version of Diagnoser, the message says which one is older, and what to do.
- **The brief says what it doesn't hold.** Above the lab results, and on the Briefs page, it counts the papers in the folder that nobody has read, the ones read but not checked, and files added since the folder was last looked through. It says so when a folder can't be opened. With no abnormal result it no longer prints a dash: it says that no results are checked in yet, or that the checked papers show none and how new they are. An empty medicine list says whether you confirmed that you take nothing. It says that no result is outside the lab's range only for results it could compare. One with a mark or value it can't judge, such as "High Risk", "Detected" or "<10" against a limit of 5, is named with what the lab printed, or counted when there are many.
- **Trends without the jargon.** When no blood test is on a chart, the page says which results were read and what each needs, with one button to sort them out. It no longer talks about LOINC or updating a database.
- **No start date that nobody gave.** The form for a new dose no longer fills in today. Left empty, Medications and the brief say that the date isn't known, and the brief still gives since when the medicine has been taken. The same goes for a new dose of a medicine with planned dates: it no longer takes the plan's first day.
- **The quick note on Home can start an issue from its own words.** With no fitting issue you no longer have to leave and lose the note: give the new issue a name and press **Save this note**.
- **New papers without a reader key.** The page now says first how many files need the key, with one button to add it. It offers to read only what can be read without it. Setup says plainly that the key is needed for PDFs and photos.
- **Papers that weren't read never look finished.** Unless every paper was read, the page first says how many papers were read and how many weren't, then why in ordinary words (the reader key was refused, no internet or a connection that broke off, the reader is busy, or it has reached its limit), with one button to go on with. A paper sent when the connection broke off isn't sent again by itself, because it may have been paid for. "3 of 3 files done" is now "0 of 3 papers read".
- **No page asks you to type a command.** Each message names the button or page to use. Where there is no button, it says to ask the person who set Diagnoser up.
- **Dates that haven't come yet are refused** for the start or end of a problem, a check-in, a medicine's start or stop, a home reading and a birth date. The message spells the date out, such as "3 Jun 2027 hasn't come yet", and for a home reading it gives this computer's own time. Planned dates of a medicine may still lie ahead, and an issue saved earlier with such a date can still be edited.
- **Dates with the month as a word** ("6 Mar 2027") on Medications, the brief and its preview.
- **A medicine taken every few weeks:** "How often" now also offers every two weeks, every four weeks and once a month.
- **"Confirm: nothing is being taken"** is offered only when the list is empty and your papers name no medicine that is still waiting to be sorted out. While the database is missing, damaged or older than your checked papers, the page asks you to press Update database first.
- **Converted results on Trends** no longer show more decimals than the paper printed: a creatinine of 76 umol/L reads 0.86 mg/dL, not 0.859712. A value close to a limit keeps the decimals that show which side it is on: 1.301, not 1.3, beside a limit of 1.3.
- **Long texts are printed whole.** On the brief, an issue's name and where it is, a test's name and a line under "Still to be done" go on to a second line instead of being cut at the edge of the column. A brief that is too long for one sheet runs on to a second.
- **A refused form keeps what you typed.** When a date is refused, or anything else, the form for an issue, a check-in, a medicine or a person comes back filled in, opened, with a link to it beside the reason.
- **After a quick note on Home,** "Check-in saved" and the undo button stand at the note box, where the page opens, not at the top of the page.
- **"Still to be done"** is the new name of "Open loops" on the brief. In the preview, each line has "Already done? Take it off this list", which leads to its **Done** button on Trends.
- **A bigger Print button** on the brief's preview, and a line after you press it that says the print window should be open. The main button of each step on Medications and Review is bigger too.
- **Undo a stop.** After **Stop it** on Medications, the message that it is saved has **Undo the stop**, which puts the medicine back as it was.
- **The emergency words stand beside every place you type a symptom:** the questions on Briefs, a new issue, a check-in and Home's quick note, not only the history questions. They are the same fixed words and read nothing you type. They also stand above a phone note you edit, an AI tool's questions, and an issue started from a symptom in a paper.
- **Trends says what isn't on a chart.** Above the tests it names each result that has none, and below them it gives the latest value, the lab's flag, the date and why: the test isn't confirmed yet, there is no date, the unit is unknown, or the result isn't a number. Where Diagnoser thinks it knows the test, one press confirms it there and the chart appears.
- **Plainer words** on Home, Review, Briefs and Trends:
  - A save no longer adds "Database refreshed". The page's own message says it is saved, and a refresh that failed is still reported.
  - Home asks whether you use Claude or Antigravity, and says what they can read and when. The technical details are in one line below.
  - Pages name the person instead of showing "profile pa". The box for hiding a name says what hiding does.
  - The brief says "1 difference between this list and the patient's papers is not checked yet", and the preview links to where you check it.
  - Briefs says that the saved PDF is a short summary and then copies of the pages it cites, and how many of each.
- **Medications page:**
  - **Stop it** and **New dose** come first when you open a medicine, above the corrections and planned dates.
  - **Correct the name** of an entry. Its history, dates and links stay, and safety rules still know it by the earlier name. Update every computer before you correct a name: an older version doesn't know the correction.
  - **Two entries with one name:** a stop, dose change or list from the phone goes to the one that was on your list on that date. If that fits both, or it is a start, it waits on the Phone queue page, which shows what was sent and the entries it fits. You make the change on Medications and then remove it there. Before, it went to the entry added last. The phone Form shows such a name once.
  - **A medicine's own name now comes before a name you saved on the Phone queue page.** A saved name that is no longer used says "not used" there.
  - **Adding a medicine asks "Are you taking this now?"** One you take now is on the current list even when you don't know since when.
    - The start date of an entry that isn't marked as taken is empty now, not today's date.
    - A form that can't be saved keeps what you typed.
  - "Last taken before" is now **Date you stopped**, with what it means beside it: the first day you no longer took it.
- **Make your backup key and restore a backup on the page,** under Encrypted backup on Setup. Neither needs a typed command any more.
  - The key is shown once and used only after you paste it back and say you kept it. Diagnoser doesn't keep it: if you lose it, nobody can open your backups.
  - Restoring first checks the whole backup and shows what is on this computer beside what would come in, as counts and dates. Records already here are never deleted or mixed in: they are set aside in their own folder, and only when you say so.
  - If a restore fails, is cancelled or the computer turns off in the middle, your records stay as they were. A wrong key, a damaged file and a backup from a newer version are each said in plain words. Damage at the very start of the file looks the same as a wrong key, so then the page says that it can be either.
  - After a restore, the page names the folders your papers are read from, and says what to do about papers that can't be opened.
  - A backup that was cut short leaves no unfinished file behind for good: the next backup to that folder removes it.
  - The typed commands work as before.
- **One setup file for Windows:** download [Setup-Diagnoser.cmd](https://github.com/astevegreen/diagnoser/releases/download/windows-setup/Setup-Diagnoser.cmd), double-click it, and it installs Diagnoser, asks where your medical papers are, and puts an icon on the desktop and in the Start menu. No typed commands and no settings files to edit.
  - Run it again to update. Your papers, records and settings stay. If the new version can't be installed, the one you had is put back.
  - Windows warns about an unknown publisher, because the file isn't signed.
  - Setting it up by hand still works as before, and is the way if you want the data in Google Drive or log from a phone. If you set it up by hand, keep updating it that way: the setup file makes a separate copy.
  - `uv run diagnoser init` takes `--records` with a folder of papers, so `machine.toml` needs no hand edit.
- **For development: AI playtests.** AI testers play invented people, from someone who barely uses a computer to a physician who writes code. They use the real page through pictures, a mouse and a keyboard, from first setup to months later, on a sealed practice machine with invented papers. They can't see the code, the docs or your records. The report shows where they got stuck and whether they caught values that were read wrong on purpose. How to run a round, and what it can't tell you: `docs/playtests/README.md`. Nothing in the app changes.
- **Less common tests have their own records:** EEGs, allergy skin tests (prick, intradermal and patch), bladder function tests (urodynamics, urine flow), gut motility and reflux tests (manometry, pH monitoring, gastric emptying, transit, hydrogen and methane breath tests) and balance tests (VNG, caloric, vHIT, VEMP, rotary chair, posturography).
  - Trends charts their numbers under **Test numbers**, and Search and Review handle them like the other tests. Values stay as printed: a grade such as "2+" or a word such as "negative" is kept and listed, never turned into a number or drawn. Nothing says what a value means.
  - **A positive skin test is never added to your allergy list** unless the document itself says you are allergic. Review flags an allergy that a skin test in the document tested and that no line seems to call an allergy. The histamine and saline controls are marked as controls.
  - Two values share a chart only when the allergen or measure, side, technique, phase, body position and time point all match.
  - **What stays elsewhere:** allergy blood tests (IgE) and the urea breath test are lab results, and a post-void residual in an ultrasound report stays an imaging measurement. Review flags an IgE, a skin test or a breath test read into the wrong list.
  - **What the report concludes** is kept whole: with the imaging studies when the test was made with images or a tracer, such as a gastric emptying scan, otherwise in the document's notes.
  - "Mentioned, not found here" and the follow-up suggestions know these tests by name.
  - AI agents read the results, except those from a document with words that speak of a pregnancy or a birth. It goes by a list of such words, so an unusual wording can be missed.
  - **What it costs:** nothing for documents already verified or waiting on Review; they are never sent again on their own. To pick these results up from one of those, press Correct and add the rows by hand, which is free, or have it read again, which is optional and charged once more.
  - A FHIR import still keeps these tests as lab results.
  - Update every machine before verifying a document with one of these tests, then run Update database: an older version doesn't know them.
- **Photos, Word files and saved web pages can be read.** Scan again after updating; files of these kinds that were listed as "other" are picked up.
  - **Pictures** (JPG, PNG, TIFF with all its pages, WebP, and HEIC from an iPhone) are read like a scanned page, with the same checks and full review. A sideways phone photo is turned upright.
  - **You choose which pictures are documents.** A picture is never sent anywhere until you mark it as one under **Pictures** on the Inventory page; a photo of skin or of a person can stay out for good. The choice lasts through later scans.
  - Only the picture itself is sent and kept. Its hidden details (place, phone, time, thumbnail) are left behind.
  - **Word files** (`.docx`) and **web pages** (`.html`, `.htm`) are read as text, like Markdown notes: a table row stays on one line, names on your privacy list are masked before anything is sent, and Review shows the numbered text and says what was left out (hidden text, deleted text, pictures).
  - Not read: older `.doc` files, `.docm`, `.mhtml`, and files with a password. Save them as `.docx` or PDF.
  - Documents you already have keep their ids and aren't sent again. Each new document costs what a page or a note costs today.
- **A check-in reminder by mail,** off until you turn it on: "Time for a quick check-in", once, 14 days after a medicine or supplement is started, on the phone or on the Medications page.
  - The mail names no medicine, issue, person or date. It goes only to the Google account that runs the phone Form's script, so in a household with one script it is that one mailbox for both people.
  - It needs a second script file, a setting that says whose starts count, and Google's permission to send mail: the steps are in `docs/phone-form.md`, in one list with the warning-sign boxes. Without them the phone Form works as before.
  - Diagnoser writes only the due days for it, never the start date or what was started. A save on the Medications or Phone queue page now updates the Form's choices too, without waiting for an import.
- **Questionnaire scores** (such as PHQ-9, GAD-7, AUDIT-C or a disability index) have their own records, with a **Questionnaires** section on Trends: one chart for each questionnaire, part and highest possible score.
  - The score is kept as printed. Nothing is added up, and the maximum and the severity are kept only when the document prints them. Review flags a score, a maximum or a severity the page doesn't show, and a severity that only the key gives.
  - Answers to single questions aren't kept, whichever question it is, and Review refuses a row that reads as one. A document saved as plain text still holds whatever its text says.
- **Cultures and antibiotic results** have their own records, with a **Cultures** section on Trends: the sample, what grew and how much, or the report's own "no growth", and each antibiotic with its value and its S, I or R as printed.
  - Each antibiotic row names its own organism, so two organisms on one report can't swap results. Review compares each one with the heading it is printed under, and flags any it can't place, any given twice for one organism, and any the page prints more often than was read.
  - A test for one named germ, such as a PCR or an antigen test, stays a lab result.
- **For both:** Review lets you correct, drop or add rows, Search finds them, Trends counts them per document, and a later one can be suggested as the answer to a follow-up that names it. AI agents read them, except a questionnaire asked around a birth and a culture of a pregnancy's sample. A differential can cite a score as a symptom and a culture as a lab.
  - FHIR imports read total scores and cultures, for new imports only. An answer to one question is skipped and counted when its code, name or wording says it is one, and so is an antibiotic the file doesn't tie to one organism.
  - **What both cost:** nothing for documents already verified or waiting on Review; they are never sent again on their own. Reading one again is optional and is charged once more. For a document verified before this, press Correct and add the rows by hand, which is free.
  - Update every machine before verifying a document with either, then run Update database: an older version doesn't know them.
- **Suggested codes for more blood tests** on the LOINC map page: troponin I and T, BNP and NT-proBNP; antibodies to thyroid peroxidase (TPO), thyroglobulin and the TSH receptor (TRAb), and TSI as a percent of baseline; ANA titer, rheumatoid factor, anti-CCP, anti-dsDNA and tissue transglutaminase IgA; and total IgE. Nothing changes until you save a code there and press Update database.
  - High-sensitivity and conventional troponin have separate codes and never share a chart. A "Troponin I" in ng/L gets no suggestion, since its name doesn't say it is high-sensitivity.
  - No ranges are drafted, so the lab's printed range stands. An ANA titer such as 1:80 keeps its printed form and isn't charted.
- **Suggested codes for routine blood tests** on the LOINC map page: blood count, metabolic panel, liver, lipids, A1c, thyroid, iron, vitamins, CRP and ESR. New to the charts, and suggested too: reticulocytes, haptoglobin, ammonia, ceruloplasmin, IgG, IgA, IgM, complement C3 and C4; CEA, CA 125, CA 19-9, CA 15-3, CA 27.29 and AFP; levels of eight medicines; and IgE to 20 common foods and inhalants. Nothing changes until you save a code there.
  - A name that urine or another fluid often shares, such as Glucose, Sodium or WBC, gets a suggestion only where the report records a blood specimen. A bare "eGFR" gets none, because the equations differ.
  - More spellings of a unit are understood, such as `x10(3)/mcL`, `unit/L`, `gm/dL` and `mcIU/mL`. The printed unit stays as printed. Press Update database to chart results already coded.
- **Blood glucose as a home reading**, in Add a home reading on Trends: mg/dL or mmol/L and, if you like, fasting, before a meal, after a meal or bedtime. Each of those has its own line, in mg/dL, with the typed value in the hover.
  - It is kept apart from your lab glucose: never on the same chart, never counted as a lab result, never judged by your set ranges, and "fasting" here marks no blood draw as fasting.
  - AI agents read it as they read the other readings you type. Update every machine: an older version counts a glucose reading as one it can't read.
- **The issue timeline shows the home readings you typed**, in a row of their own under the documents' records: the day, what you measured and how many, never the value. A new one shows at once, and one you remove goes at once.
- **Warning-sign boxes on the phone Form.** A check-in sent from the phone can now carry the same boxes as the Issues page, so the safety rules you accepted read it when it is imported, with the same banner and hold on the differential.
  - **You add the question by hand,** once per Form, after updating every computer and pasting the new script: the steps, in order, are in `docs/phone-form.md`. A Form without it keeps working as before.
  - The Form itself can't show a warning, and its help text says so, after the page's own emergency line. Nothing ticked is stored as nothing said, never as a no.
  - A ticked choice that isn't one of the boxes is never guessed into one. The import counts it, and the Issues page and Search show it with the check-in.
- **Ask my records**: in Claude Code, `/ask-records when was my last ferritin?` answers from your records, each fact with its document, date and page. When nothing is found it says so, with how many documents haven't been read yet. It looks things up through the scrubbed commands agents already have, and never says what a result means.
- **Family history** has its own records: which relative, which illness, whether they have it or the document says they don't, the age it began and, when it was the cause, the age at death.
  - A relative is stored by relation only ("mother", "maternal aunt"), never by name, birth date or year. A date or a year in the illness or the detail is masked, and Review refuses one you type.
  - A relative's illness is no longer mixed up with your own: the prompt says so, and Review flags a condition of yours that the page prints only beside a relative.
  - Review lets you correct, drop or add rows, Search finds them, and Trends counts them per document. FHIR imports read them too, for new imports only; an entry whose wording leaves it unclear whether the relative has the illness is skipped and counted.
  - AI agents read them, and a differential can cite one only as family history, always with whose it is.
- **Numbers from heart, lung, sleep, nerve, hearing and eye tests** (such as ECG intervals, ejection fraction, FEV1, sleep apnea index, nerve conduction speed, audiogram thresholds, eye pressure) are read as kinds of their own, with a **Test numbers** section on Trends.
  - Each chart is one measure at one site under one condition, such as before or after a bronchodilator. Two methods get a line each, never joined; a report that prints no method gets points with no line.
  - Nothing is converted, only a printed range is drawn, and nothing says what a value means. A value such as "55-60%" is listed with the reason, not drawn.
  - A stored ECG, echocardiogram, lung, sleep or nerve test now answers a mention of one in "Mentioned, not found here", and can be suggested as a follow-up's answer, when its own words name the test. A number that several tests print, such as an ejection fraction, is only offered as a possible match.
  - **What both cost:** nothing for documents already verified or waiting on Review; they are never sent again on their own. Reading one again is optional and is charged once more. For a document verified before this, press Correct and add the rows by hand, which is free.
  - Update every machine before verifying a document with any of these, then run Update database: an older version doesn't know them.
- **AI agents can read the home readings you type on Trends**, so a differential no longer misses them. Each is marked as typed by you, and nothing says whether a value is high or low.
  - In the device text, the names and identifiers on your privacy list are masked, and so are a device's own numbers: a serial number, a Bluetooth address, or any run of six or more digits. A name on no list isn't recognised, so leave names out of that box.
  - A reading you removed isn't shown. `context` lists the newest 30 of each sign, arm, position and device, and counts the rest; `query` has them all, in `home_readings`.
  - Press Update database once after this update, so readings typed earlier are included. After that, saving a reading refreshes the database by itself; a reading that another computer saved makes a differential ask for Update database first.
- **Charts of vital signs, and a form for home readings**, both on Trends.
  - Each sign has a chart for readings taken at a clinic, one for home, and one for readings whose document doesn't say where. They are never joined. Blood pressure is one chart with a systolic and a diastolic line, and each arm, position and device has its own line. Weight, height and temperature are drawn in kg, cm and °C, with the printed value in the hover.
  - A chart shows only the range a report printed. The page says nothing about whether a value is high or low.
  - A reading that can't be charted is listed with the reason: a name or unit with no chart, a value that isn't a number, or no date. A home reading with no date is listed, never put on its document's date.
  - A reading that two overlapping FHIR exports both hold is drawn once.
  - **Add a home reading** takes blood pressure, pulse, temperature, oxygen, breathing rate, weight or height, with the time and, if you like, the arm, position and device. It shows at once, beside the home readings from your documents. The form refuses only what can't be a reading, such as a future time. Saving the same reading twice asks first, and a mistyped one can be removed, and brought back later from Removed readings.
  - Typed readings are found by Search.
- **Vital signs, vaccinations and procedures** now have their own records. Extraction reads them from visit notes, vaccination records, operation and pathology reports, checks them against the page, and Review lets you correct, drop or add each one.
  - **Vital signs** (blood pressure, pulse, temperature, oxygen, height, weight) keep the arm, the device, the position and whether they were taken at a clinic or at home, when the document says so. A blood pressure such as 128/82 becomes two values, after the check against the page; anything that isn't plainly two whole numbers stays as printed. Trends charts them (above).
  - **Vaccinations** say given or not given, and **procedures** say done, planned or not done, everywhere they are shown. Only what happened has a date, and the date keeps what is printed: "2019" stays a year. Vaccine lot numbers and the names of the people who gave or did them aren't kept.
  - Search and the issue timeline show them, and Trends counts them per document. A procedure done after a follow-up was written is suggested as its answer; a planned or cancelled one never is. In "Mentioned, not found here", a stored report of a colonoscopy, endoscopy or biopsy settles a mention, and a line in a surgical history doesn't.
  - FHIR imports read vaccinations and procedures, and keep vital signs as measurements instead of lab results. This holds for new imports only; one marked not done or entered by mistake is skipped and counted.
  - Agents read every vaccination and procedure in `query`, `doc` and `context`, scrubbed, without the place a vaccine was given. A document that holds a fetal or obstetric measurement still keeps all its measurements from them, vital signs included.
  - **What it costs:** nothing for documents already verified or waiting on Review; they are never sent again on their own. Reading a staged document again by its id, or one whose earlier reply was refused, is charged once more. For a report verified before this, press Correct and add the rows by hand, which is free.
  - Update every machine before verifying a document with any of these, then run Update database: an older version doesn't know the tables.
- **Many more lab tests can chart.** Hormones (testosterone, estradiol, progesterone, FSH, LH, prolactin, AMH, cortisol, DHEA sulfate, PTH), ApoB, ApoA-I, lipoprotein(a), homocysteine, cystatin C, urine albumin, protein and creatinine with their ratios, urine pH and specific gravity, PSA, GGT, creatine kinase, LDH, lipase, amylase, direct bilirubin, clotting tests, stool calprotectin and stool elastase have codes and standard units.
  - The LOINC map page suggests the code for each printed name; you still save it. Names printed for more than one specimen, such as "Protein" or "Cortisol", get a suggestion only when the result records its specimen.
  - Lipoprotein(a) in mg/dL and in nmol/L stay two charts, and so do the two kinds of D-dimer (FEU and DDU): neither pair converts.
  - No ranges are drafted for these tests, so the lab's printed range stands. Nothing is read again, and nothing is charged.
- **Gut microbiome reports** have a page of their own, linked from Trends: each report's values under its own headings (diversity, phylum, genus, species, balance scores), with the printed range and flag, and the stool tests of the same report, such as calprotectin, beside them. Long groups start closed.
  - A value measured on two or more days by one lab gets a chart. Lab, method, heading, unit and name must all match: two labs, or two methods, never share a chart, and reports that print no lab name get points with no line. A renamed phylum (Firmicutes, now Bacillota) stays one line, under its printed names.
  - Only printed values are shown: nothing is worked out, and nothing says what a value means.
  - "Mentioned, not found here" also lists a stool or gut microbiome test that a record mentions and no report holds.
- **Body scans**: DXA, bone density and Bod Pod reports now keep their numbers. Extraction reads each printed value with its site, date and device, checks it against the page (a lost minus sign or a swapped column included), and Review lets you correct, drop or add rows. Trends has a Body scans section with a chart per measure and site: body fat %, fat and lean mass, bone mineral content and density, T-score, Z-score, visceral fat, weight and resting metabolic rate. Two methods or two scanners are never joined into one line, and nothing says what a value means. The same table is ready for gut microbiome values and sizes on an image.
  - Search, the issue timeline, follow-up suggestions and "Mentioned, not found here" use these values too: a stored DXA report now answers "bone density scan".
  - Agents read them in `query`, `doc` and `context`, except every measurement of a document that holds a fetal or obstetric one.
  - **What it costs:** nothing for documents already verified or waiting on Review; they are never sent again on their own. Reading a staged document again by its id, or one whose earlier reply was refused, is charged once more. For a report verified before this, press Correct and use **Add a measurement**, which is free.
  - Update every machine before verifying a body scan, then run Update database: an older version doesn't know the table.
- Banners now link to where the problem is fixed: a page or button they name is a link straight to it, and a finished extract links to Review. A link into a closed list or section on Setup opens it. An extract that read nothing now says so, instead of "Extracted 0 file(s) ... ready for your review".
- Setup's step for extracting and reviewing records is also done when every extracted record was dismissed.
- **Semen analysis results can chart.** Volume, concentration, total count, motility, normal forms, vitality, pH, liquefaction time, white and round cells, DNA fragmentation (flow cytometry) and total motile count have codes and standard units. The LOINC map page suggests the code for each printed name; you still save it. "Volume", "pH" and "WBC" are suggested only for results whose specimen is semen, so urine and blood results of those names stay apart.
- "Mentioned, not found here" also lists a semen analysis that a record mentions and no report holds.
- Setup shows **Update database** at the top, where it was hidden in the closed list of steps. Records waiting for review no longer hold Setup on step 7: Review records is the first button there, and the next step moves on once at least one record is verified.
- The brief's lab section is now headed "Abnormal labs": it lists flagged and out-of-range results, and never checked for drift.
- Home's loose ends now list a missing backup, or one over 30 days old, with a link to Setup's backup section.
- The brief shows a planned course's last day under its start date.
- Medications can now record why, or that you stopped early, for an item whose planned dates have ended.
- In the brief, blood and urine results of one test name that has no code now get a row each, with their own earlier values.
- Trends stays on My set range after you close a follow-up or switch person.
- `context` (what the AI reads for a differential), its paper search and saving its result now wait for Update database after a birth date or sex change, as the set ranges do; Setup and Home say so too.
- Saving a privacy list now says how many entries it removed, and asks first before a save that would empty a box with saved entries.
- The brief shows the specimen beside a test name when results of that name came from different specimens (blood and urine).
- A Garmin or wearable import folder whose extract is missing is now reported, like an empty one.
- An edit made to your laptop's copy of a phone answer (close, rename, remove) is no longer lost once the two computers sync.
- Medications flags a phone answer that ended up logged against two items.
- A literature search keeps a test name's wording such as "direct" or "high sensitivity", so those tests search apart from their plain namesakes.
- Repeated table exports: a result with no printed specimen is no longer marked a copy of a urine one when a closer match or a second specimen could be the right one.
- Review now highlights a text result (such as "Detected") that was only found after the next test's name on the same line.
- A medication stop or dose change logged for a later day now says on Medications when it takes effect, with no forms that could only fail; until a later dose change's day, only the earlier dose is current, in the brief too.
- A refused privacy-list save keeps what you typed on the page, under the saved list, so it can be copied across.
- Setup's privacy list boxes show what is saved again. Since the guided Setup page they came up empty, so saving replaced a person's whole list with only what was just typed: check each list on Setup.
- **Mentioned, not found here**: Trends lists what the records name but don't hold: a referral with no later visit note, a scan or test with no report, and a follow-up past its date with no answer, each with the line that mentions it. Mark one as have it, asked for it or not needed, and undo it. **Draft a request** fills in a letter and a portal message to edit and copy, with blanks for what isn't known; it is never saved or sent. The list matches words only, says what it couldn't check, and never says the records are complete.
- **Search on the page**: a box in the sidebar (under the top bar on a narrow window) finds words in the records of the person shown: results, notes, medications, conditions and allergies, imaging, follow-ups, issues and check-ins, each with its date and a link to the item. Whole words and word starts, any case; with several words an item must hold them all; the newest 20 of a kind are listed and it says when there are more. It runs on this computer with no AI, and the words typed are never put in an address, a log or a file. It says "Nothing found" only when everything could be read: otherwise it names what it couldn't search, or how many documents and phone entries aren't read in yet.
- **Flare check** (drafted, off until you accept it for a person on Safety rules): two separate checks of an issue's newest severity score, above its check-ins on the Issues page. One asks whether the score is unusual for the person, against their own earlier scores; the other whether the rise is as large as a published worsening figure. Each shows its numbers, sources and technical choices. With few check-ins it says "Not enough check-ins yet", and when saved entries can't be read it says so instead of giving a calm answer. Update every machine before accepting it: an older version can't read the rule.
- **No loose ends today**: Home opens with what needs you for the person shown (open red flags, overdue follow-ups, the medication list's confirmation and items to reconcile, then one row counting the Records & setup pages that do), or says nothing is left, with what was checked and when. It never says so when the database is missing or behind or something couldn't be read; it names that instead, and says when no red-flag rules are in force or few lab results are read in. Setup progress moved below the health cards.
- A simpler sidebar: Home, the health pages and one **Records & setup** link, which counts the upkeep pages that need you and lists them all with what each is for. Garmin and Genome show only for a person with that data. No page is removed and every address still works.
- **Safety rules**: a page with eleven drafted red flags and medicine signals, each with its sources and exact message. All are off until you accept them for a person; where the sources leave a choice, you pick. Check-ins (and phone quick notes you confirm) have warning-sign boxes, which are what the rules read, never typed words. The Issues page says whether any rule is in force, and that no banner doesn't mean all clear.
- Setup's Scan, Import, Extract and Backup buttons start again: the page's own security policy had blocked their live progress in the browser.
- Backup keys have a name: a short fingerprint, the same on every computer, shown by `backup --new-key`, `backup --check`, every backup and Setup. "Backup key 2" is gone, since it depended on which computer counted.
- **A backup key that only the shared Drive file lists is no longer used until you confirm it.** Home and Setup show its fingerprint, and Setup has the button; the command line can't confirm it. A second computer that has no key of its own refuses to back up until then. No key is dropped, and old backups open as before.
- Setup checks the backup folder when you choose it (**Check and save this folder**) and keeps showing the warning when the saved folder is on Google Drive, the records' disk or C:.
- `restore` leaves no empty folders behind when it fails or is stopped, says how many files went where if a move fails, and fills in the raw root folders when it writes a new `machine.toml`.
- Setup's extract page lists files that look like a new copy of a document already read. **Different document** clears the warning, for later files of that name in that folder too.
- The LOINC map can hold a code for a test name with one specimen, so blood and urine results of one name get their own codes. The page lists a name's specimens apart, says when one code would cover several, and says when the map has changed since the last database update. Existing entries work as before. Update every machine before saving a code for a specimen: an older version refuses that map file.
- The brief can judge labs against your set ranges, in the owner's words ("within set range", "above set range", "below set range", "can't tell from this result"); agents reading it get only the verdicts that date no pregnancy or menopause period. Its History line now ends with a "Not sure:" group.
- Set ranges: eGFR by the older MDRD equation keeps the lab's printed range, a fasting glucose test is judged without a fasting mark, "Keep the lab's printed range" is one form per test, and a changed birth date or sex reads as out of date until the next Update database.
- **Read results from this**: a document kept as a local note can be read for results. A page shows its pages and cost before anything goes to Gemini, the rows go through the usual review, and the note stays as it was until they are verified, or for good if the reading is set aside.
- Every page says what the last database update had to skip, where, and what to do: event lines that can't be read in full, Garmin or wearable imports whose stored extract is old or damaged, and second copies of a phone response that differ. An unreadable import no longer blocks the rest, and the next import reads its archived original again.
- **Panel names**: a page where the owner accepts, changes, declines or withdraws drafted panels (lipid, CBC, metabolic, liver, thyroid), each with its sources. A follow-up that names an accepted panel then finds a later report and says how much of it the report holds ("1 of 4 tests"); the brief prints the report that may answer an open loop beside it. Nothing counts until accepted, and only the owner closes a follow-up.
- A guided tour on made-up records: a quick look at Setup, then one problem from a check-in to the doctor's brief, with the reader doing each step. Home offers it once per person and keeps a **Take the tour** link; it opens in a demo window of its own and never touches real records.
- Saving a possibility's status refreshes the database, as check-ins and medication saves do, so the brief opens without a manual Update database.
- Agents see the Genome reports beyond the PGx card: `context` lists their findings with citable refs (curated columns, values as written), and `query` reads every row.
- Per issue, the owner chooses on the Issues page which labs a differential sees: every test or only the tests they tick, and how many of each test's newest results (six until changed). `context` follows the choice and says which applied.
- Check-ins offer the person's own words first: the Issues page's character and trigger chips start with the words already used for that issue, and the phone Form's choices with the profile's most used words (any holding an identifier left out), then the body system's suggestions.

## [0.9.0] - 2026-12-09

Release candidate: every planned milestone is built and tested on synthetic data. 1.0.0 follows the first end-to-end run on real records.

### M0: guards, doctor and backup
- A privacy guard keeps agents and the shell away from real data; the command line offers only an allowlist of commands, whose output is redacted to profile tokens, document IDs and counts; owner-only actions live on the page.
- `doctor` checks the machine, the data folder and the OCR engine, and says in plain English what to fix.
- Encrypted one-click backup, with the inbox imported before it is archived.
- A local page with a guided Setup, a dashboard, grouped navigation and a profile switcher.

### M1: records
- Inventory of the raw folders: counts, page classes, profile assignment, excludes and forget-missing.
- FHIR bundle import, with imported times kept in each profile's time zone.
- PDF and scan extraction: pages are transcribed by Gemini (paid tier, transcription only), numbers on scans are checked by a local OCR engine, and poor scan pages are re-sent at the highest resolution; results are staged for review.
- A review screen beside the original pages: confirm tables, drop a wrong row, reopen a verified document, redact names.
- Markdown and text documents, with line citations; mapped lab tables from other sources; de-duplication with an override page.
- Normalization to LOINC and standard units through a hand-confirmed map, with unit conversions for the common panels (CBC, CMP and eGFR, lipids, thyroid, iron studies, vitamins); RxNorm ingredients.
- Trend charts per test, a timeline, medication strips under each chart, and a spot-check of imported records.

### M2: medications, phone and wearables
- A medication log with reconciliation against the records, and agent proposals the owner confirms.
- Pharmacogenomic medication cards from a Genome export, and the export's other tabular reports listed on a Genome page as written.
- Openly sourced drug labels and supplement ingredient lookup, cached.
- A phone Form per profile, imported as events; unmatched entries can be mapped on a page.
- Issues and check-ins with red-flag plumbing, and an issue timeline chart.
- Garmin import with weekly volume, HRV and training load.
- Wearable CSV import through source mappings, with a preferred source per metric.

### M3: possible diagnoses
- A differential page built from a structured prompt; recorded runs are checked against the evidence.
- Guarded PubMed search from the differential page.

### M4: the brief
- A one-page doctor brief as PDF with a cited-pages appendix, a section-toggle preview, a Briefs page and questions drafts.
- The brief carries a "not medical advice" line.

### M5: follow-ups
- A scanner for follow-up actions in reports, suggested answers from later documents, and an open-loops list that can be closed or dismissed.

### M6: sharing
- `share-check` looks for personal strings in the copy to share and in past commits.
- A share kit: planning notes stay out of the shared copy.

### User experience
- Plain-English labels, sliders and chips, inline help and fixes for common errors.
- Live task progress with cancel controls, date pickers, and half-screen and phone layouts.
- A fixture demo (`serve --fixtures`) with a sample differential and search.
- A faster parallel test suite, and a weekly CI run that follows the Windows setup guide on a clean machine.

