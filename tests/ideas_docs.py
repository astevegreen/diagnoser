"""Five invented documents that mix facts with guesses, each as text and as a PDF, with the reply Gemini would send: shared
by the tests of ideas and symptoms (ideas.py). One further document is a FHIR bundle."""

import dataclasses
import json

from diagnoser import (
    extract, fixtures, inventory, rebuild, review_files, review_save, review_screen, sending, setup_waiting,
    transcribe,
)
from diagnoser.fixtures import fhir_bundle
from diagnoser.inventory import sha256_file
from diagnoser.pdflib import pymupdf

DAY = "2025-03-14"
JOURNAL = "\n".join([
    "My health journal",  # 1
    "Tingling in both feet since March 2024, worse at night.",  # 2
    "I think it could be zindlewort deficiency.",  # 3
    "Asthma, diagnosed at the clinic in 2012.",  # 4
    "Probably glimmer syndrome too.",  # 5
    "Maybe allergic to walnuts, my mouth itched once.",  # 6
    "The tingling came back after a long walk.",  # 7
])
JOURNAL_REPLY = {
    "conditions": [{"line": 4, "label": "Asthma", "onset": "2012"}, {"line": 5, "label": "Glimmer syndrome"}],
    "allergies": [{"line": 6, "substance": "walnuts", "reaction": "itchy mouth", "certainty": "suspected"}],
    "symptoms": [{"line": 2, "title": "tingling in both feet", "body_site": "feet", "onset": "March 2024", "course": "worse at night",
                  "triggers": "a long walk", "status": "active"}],
    "ideas": [{"line": 3, "kind": "cause", "label": "zindlewort deficiency", "raised_by": "self"}],
}
CHAT = "\n".join([
    "You said:",  # 1
    "My left knee has ached since 2021. I take Examplestatin.",  # 2
    "ChatGPT said:",  # 3
    "This could be glimmer syndrome. Ask about a quartz test.",  # 4
    "Lumen drops may help. You may also be allergic to nickel.",  # 5
    "You said:",  # 6
    "My doctor ruled out glimmer syndrome last year.",  # 7
])
CHAT_REPLY = {
    "med_mentions": [{"line": 2, "name_raw": "Examplestatin", "context": "med_list"}],
    "symptoms": [{"line": 2, "title": "aching left knee", "body_site": "left knee", "onset": "2021", "status": "active"}],
    "ideas": [
        {"line": 4, "kind": "cause", "label": "glimmer syndrome", "raised_by": "ai", "ruled_out_by": "clinician", "detail": "ruled out last year"},
        {"line": 4, "kind": "test", "label": "quartz test", "raised_by": "ai"},
        {"line": 5, "kind": "treatment", "label": "lumen drops", "raised_by": "ai"},
        {"line": 5, "kind": "allergy", "label": "nickel", "raised_by": "ai", "ruled_out_by": "ai"},
    ],
}
SUMMARY = "\n".join([
    "Summary of our conversation",  # 1
    "The patient reports headaches since 2023.",  # 2
    "Likely glimmer syndrome.",  # 3
    "Plan a quartz scan.",  # 4
])
SUMMARY_REPLY = {  # what a careless reading would give
    "conditions": [{"line": 3, "label": "Glimmer syndrome"}],
    "procedures": [{"line": 4, "name": "Quartz scan", "status": "planned"}],
    "symptoms": [{"line": 2, "title": "headaches", "onset": "2023", "status": "unknown"}],
}
LETTER = "\n".join([
    "Synthetic Clinic letter",  # 1
    "Fatigue for six months. Rule out glimmer syndrome.",  # 2
    "Hypothyroidism, on treatment.",  # 3
    "CBC with differential was normal.",  # 4
    "Allergy: possible penicillin.",  # 5
])
LETTER_REPLY = {
    "conditions": [{"line": 3, "label": "Hypothyroidism", "status": "active"}],
    "allergies": [{"line": 5, "substance": "penicillin", "certainty": "suspected"}],
    "symptoms": [{"line": 2, "title": "fatigue", "onset": "six months", "status": "active"}],
    "ideas": [{"line": 2, "kind": "cause", "label": "glimmer syndrome", "raised_by": "clinician"}],
    "notes": [{"line": 2, "section": "assessment", "text": "Fatigue for six months. Rule out glimmer syndrome."},
              {"line": 4, "section": "labs", "text": "CBC with differential was normal."}],
}
DOCS = {"journal": (JOURNAL, JOURNAL_REPLY, "self"), "chat": (CHAT, CHAT_REPLY, "ai"), "summary": (SUMMARY, SUMMARY_REPLY, "ai"),
        "letter": (LETTER, LETTER_REPLY, "provider")}


def paged(reply: dict) -> dict:
    """The same reply for a PDF of one page: a page where a text has lines."""
    return {t: [{"page": 1} | {k: v for k, v in r.items() if k not in ("line", "line_end")} for r in rows] for t, rows in reply.items()}


def bundle() -> dict:
    """The fixtures' FHIR bundle with a condition a clinician only suspects and an allergy nobody confirmed."""
    out = fhir_bundle()
    by_id = {e["resource"]["id"]: e["resource"] for e in out["entry"]}

    def add(source, rid, code, status):
        out["entry"].append({"resource": by_id[source] | {"id": rid, "code": {"text": code}, "verificationStatus": {"coding": [{"code": status}]}}})

    add("cond-1", "cond-maybe", "Glimmer syndrome", "provisional")
    add("alg-1", "alg-maybe", "latex", "unconfirmed")
    return out


class Shelf:
    """The fixtures with documents of DOCS put in, read by a recorded Gemini, and verified."""

    def __init__(self, fx):
        self.fx, self.root = fx, fx.data_root
        for p in (self.root / "verified" / "pa").glob("*.json"):
            p.unlink()
        self.sent = []

    def put(self, name: str, pdf: bool = False, author: str | None = None, **changes) -> str:
        """Put the document in, say who wrote it, allow a personal one, and read it. Returns its doc_id, staged."""
        text, reply, wrote = DOCS[name]
        text, reply, author = changes.get("text", text), changes.get("reply", reply), author or wrote
        folder = self.fx.cfg.raw_roots["pa1"] / "mixed"
        folder.mkdir(exist_ok=True)
        path = folder / f"{name}.{'pdf' if pdf else 'md'}"
        if pdf:
            with pymupdf.open() as doc:
                doc.new_page().insert_text((72, 72), text, fontsize=11)
                path.write_bytes(doc.tobytes())
        else:
            path.write_text(text + "\n", encoding="utf-8", newline="\n")
        inventory.write(self.fx.cfg, inventory.scan(self.fx.cfg).inventory)
        sha = sha256_file(path)
        doc_id = sha[:16]
        sending.set_authors(self.root, {doc_id: author})
        if author != "provider":
            entry = inventory.Inventory.load(self.root / "private" / "inventory.json").entries[doc_id]
            shown = sending.outgoing(path, dataclasses.replace(entry, author=author), setup_waiting.personal_masker(self.root))
            assert sending.decide(self.root, doc_id, inventory.SEND, shown.mark, author)
        fake = transcribe.FakeTranscriber({sha: {"doc_type": "other", "doc_date": DAY} | (paged(reply) if pdf else reply)})
        rep = extract.run_extract(self.fx.cfg, fake, [doc_id], engine=fixtures._NoWordsEngine())
        assert rep.staged == 1, (rep.problems, rep.skipped)
        self.sent += fake.calls
        self.report = rep
        return doc_id

    def screen(self, doc_id: str) -> dict:
        return review_screen.screen(self.root, "pa", doc_id, cfg=self.fx.cfg)

    def verify(self, doc_id: str, **answers) -> dict:
        """Verify with the form as the page fills it in, plus `answers` (`cond_0_said="clinician"`). Returns the record."""
        model = self.screen(doc_id)
        form = {k: v or "" for k, v in model["doc"].items() if k in ("doc_type", "doc_date", "authored_by")}
        for group in model["others"]:
            for row in group["rows"]:
                form |= {f"{group['prefix']}-{row['i']}-{f}": v for f, v in row["values"].items()}
        review_save.verify(self.root, "pa", doc_id, form | {k.replace("_", "-", 2): v for k, v in answers.items()}, "desktop")
        return self.verified(doc_id)

    def verified(self, doc_id: str) -> dict:
        return json.loads(review_files.verified_path(self.root, "pa", doc_id).read_text(encoding="utf-8"))

    def checks(self, doc_id: str) -> set[tuple[str, int, str]]:
        """What Review says beside each row, as (table, row, its words)."""
        return {(g["table"], r["i"], said) for g in self.screen(doc_id)["others"] for r in g["rows"] for said in r["checks"]}

    def rebuild(self):
        rebuild.run_rebuild(self.fx.ctx, self.fx.cfg)
        return self
