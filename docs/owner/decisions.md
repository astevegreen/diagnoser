# Decisions (29 Nov 2026)

The owner's answers to the scoping questions. Where these differ from the proposal in `README.md`, these win.

1. **First-version priority, in order:** (a) get many years of records into a verified database; (d) chronic-issue tracking (for example a long-running injury); (b) the one-page doctor brief; (c) the scanner for follow-ups that were never done.
2. **Possible diagnoses:** it should suggest possible diagnoses, so the patient can use their own experience to rule wrong ones out and feed that back in (for example: "it can't be your first suggestion, I've been tested and that was ruled out").
3. **Users:** any individual, plus family or household members such as a spouse, with the option of sending a scrubbed version to others.
4. **Form:** whichever is most efficient, effective and easy to use. A standalone app with its own UI would be nice, but a repo worked through Claude Code / Antigravity (Python + SQLite + a small local page) is fine if it is much more capable.
5. **Symptom logging:** phone first. If that's complicated, logging on the phone and importing the logs on a computer later is fine.
6. **Machines:** a desktop and a laptop, with the documents in a Google Drive folder shared between them.
7. **Volume:** varies by user. Plan for scanned and digital PDFs, Garmin `.csv` files and a Google Health export in an unknown format.
8. **Country:** US lab units and drug sources first.
9. **Wearables:** one-off exports, not ongoing sync.
10. **Genome:** optional. A user who has reports from the companion Genome repo can add them as medical history and reference material.
11. **Threat model:** a lost laptop.
12. **OCR:** raw pages will go to a Google model that is good at multimodal scanning.
13. **Checking:** thorough on lower-quality scans; spot checks only for digital PDFs.
14. **Medications, vitamins and supplements:** "I also want to incorporate vitamin, supplement, and medication data. A user should be able to log which vitamins they are taking and which medications they are on so that the analyzer has all the sufficient context they need. Because medications can have side effects, it will not be able to adequately diagnose without that information."
