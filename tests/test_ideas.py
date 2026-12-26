"""Facts, symptoms and ideas kept apart, from the reply to the agents' views and the brief (ideas.py, PLAN §5.1 and §6.6). Synthetic data only."""

import json
import re
from html import unescape

import pytest
from dx_scenario import ISSUE, TODAY, scenario
from fastapi.testclient import TestClient
from ideas_docs import DOCS, Shelf, bundle
from test_differential_record import submission

from diagnoser import brief, contract, differential_record, events, evidence, fhir, ideas, issues, measurements, possibilities, query, records, review, rowdrop, share_check, trends
from diagnoser.errors import UserError
from diagnoser.fixtures import OWNER, fhir_bundle
from diagnoser.pdflib import pymupdf
from diagnoser.scrub import Scrubber
from diagnoser.serve.app import ServeState, create_app

pytestmark = pytest.mark.asks_author

PORT = 54393
ORIGIN = f"http://127.0.0.1:{PORT}"
POST = {"Origin": ORIGIN}
SAYS = review.CHECK_LABELS
LAB = {"doc_id": "d0000000000000c1", "source_kind": "digital", "doc_type": "lab_report", "doc_date": "2025-05-01", "pages": 1, "revision": 1, "machine": "desktop",
       "verified_at": "2025-05-02T00:00:00Z",
       "lab_results": [{"page": 1, "collected_at": "2025-05-01", "analyte_raw": "TSH", "value_raw": "2.1", "value_num": 2.1, "unit_raw": "mIU/L"}]}
GUESSES = ("glimmer", "quartz", "lumen", "nickel", "zindlewort")  # the words of every idea in ideas_docs


@pytest.fixture
def shelf(fx):
    return Shelf(fx)


def _client(fx):
    c = TestClient(create_app(ServeState(ctx=fx.ctx, port=PORT, mode="fixtures")), base_url=ORIGIN, follow_redirects=False)
    return c


def _text(html):
    return " ".join(unescape(re.sub(r"<[^>]+>", " ", html)).split())


# ---- the words that say a thing isn't established ------------------------------------------------------------------

@pytest.mark.parametrize("line", [
    "Probable asthma", "possible asthma.", "Asthma?", "r/o asthma", "Rule out asthma", "**Likely** asthma", "Differential diagnosis: asthma, bronchitis",
    "suspicion for asthma", "ChatGPT says asthma", "I googled it: asthma", "Asthma could be the reason",
])
def test_a_line_that_leaves_its_condition_in_doubt_is_caught(line):
    assert ideas.in_doubt("Asthma", [line, "Other text"])


@pytest.mark.parametrize("line", [
    "Asthma", "Asthma, unlikely to need treatment", "CBC with differential; asthma", "Asthma since 2012", "AI: mild; asthma", "Asthma. ruled in 2012",
])
def test_a_plain_line_raises_no_doubt(line):
    assert not ideas.in_doubt("Asthma", [line, "Possible eczema"])


def test_only_the_lines_that_name_the_condition_count_and_a_broken_label_is_read_on_both():
    assert not ideas.in_doubt("Asthma", ["Asthma", "", "Possible eczema"])
    assert ideas.in_doubt("Zindlewort deficiency", ["possible zindlewort", "deficiency, mild"])
    assert not ideas.in_doubt("Asthma", ["possible something else"]) and ideas.in_doubt("Asthma", ["possible something else"], cited=True)


@pytest.mark.parametrize(("lines", "shows"), [
    (["You said:", "text", "ChatGPT said:", "text"], True), (["**User** (10:24): hi", "**Assistant**: hello"], True), (["Me: hi", "Gemini: hello"], True),
    (["[10:24 AM] You: hi", "Claude"], True), (["Summary of our chat", "You asked about your knee"], False), (["You said:", "text"], False), ([], False),
])
def test_whether_a_chat_shows_who_speaks(lines, shows):
    assert ideas.shows_speakers(lines) is shows


# ---- what the contract takes ---------------------------------------------------------------------------------------

def test_the_contracts_hold_ideas_symptoms_and_a_suspected_allergy():
    for read, at in ((contract.validate, {"page": 1}), (contract.validate_text, {"line": 1})):
        ok = read({"doc_type": "other", "symptoms": [at | {"title": "tingling", "status": "active"}], "allergies": [at | {"substance": "x", "certainty": "suspected"}],
                   "ideas": [at | {"kind": "cause", "label": "x", "raised_by": "web"}]})
        assert (ok.ideas[0].ruled_out_by, ok.symptoms[0].onset, ok.allergies[0].certainty) == (None, None, "suspected")
        for table, bad in (("ideas", {"kind": "cause", "label": "x"}), ("ideas", {"kind": "diagnosis", "label": "x", "raised_by": "ai"}),
                           ("symptoms", {"title": "x"}), ("allergies", {"substance": "x", "certainty": "confirmed"})):
            with pytest.raises(UserError, match=table):
                read({"doc_type": "other", table: [at | bad]})
    assert set(contract.AUTHOR_LINES) == set(records.AUTHORS)


@pytest.mark.parametrize("name", DOCS)
@pytest.mark.parametrize("pdf", [False, True])
def test_the_request_says_who_wrote_the_document(shelf, name, pdf):
    from diagnoser.transcribe import GeminiTranscriber

    shelf.put(name, pdf)
    (request,) = shelf.sent
    first = GeminiTranscriber(model="gemini-test", client=object()).contents(request)[0]
    assert first.text == contract.AUTHOR_LINES[DOCS[name][2]]


# ---- Review ----------------------------------------------------------------------------------------------------------

def test_the_run_says_how_many_symptoms_and_ideas_it_read(shelf):
    shelf.put("chat")
    assert "1 symptom(s), 4 idea(s) kept apart" in shelf.report.rows_read()


@pytest.mark.parametrize("pdf", [False, True])
def test_a_clinic_letter_asks_nothing_about_a_stated_condition_and_keeps_its_note_whole(shelf, pdf):
    doc = shelf.put("letter", pdf)
    assert not {c for c in shelf.checks(doc) if c[0] in ("conditions", "allergies", "symptoms", "ideas")}
    rec = shelf.verify(doc)
    assert [c["label"] for c in rec["conditions"]] == ["Hypothyroidism"] and [i["label"] for i in rec["ideas"]] == ["glimmer syndrome"]
    assert rec["notes"][0]["text"].endswith("Rule out glimmer syndrome.") and rec["allergies"][0]["certainty"] == "suspected"


@pytest.mark.parametrize("pdf", [False, True])
def test_a_condition_and_an_allergy_the_reply_took_as_fact_are_doubted(shelf, pdf):
    reply = {"conditions": [{"line": 2, "label": "Glimmer syndrome"}, {"line": 3, "label": "Hypothyroidism"}], "allergies": [{"line": 5, "substance": "penicillin"}]}
    doc = shelf.put("letter", pdf, reply=reply)
    assert shelf.checks(doc) >= {("conditions", 0, SAYS[ideas.CONDITION_DOUBT]), ("allergies", 0, SAYS[ideas.ALLERGY_DOUBT])}
    assert ("conditions", 1, SAYS[ideas.CONDITION_DOUBT]) not in shelf.checks(doc)
    said = [r["said"] for g in shelf.screen(doc)["others"] if g["table"] == "conditions" for r in g["rows"]]
    assert said == [{"value": "clinician", "waiting": False}, None]  # offered, and the clinic's word stands until the owner says otherwise
    assert len(shelf.verify(doc)["conditions"]) == 2


@pytest.mark.parametrize("pdf", [False, True])
def test_each_condition_of_the_owners_own_note_waits_for_who_diagnosed_it(shelf, pdf):
    doc = shelf.put("journal", pdf)
    assert {c for c in shelf.checks(doc) if c[2] == SAYS[ideas.WHO_DIAGNOSED]} == {("conditions", i, SAYS[ideas.WHO_DIAGNOSED]) for i in (0, 1)}
    with pytest.raises(UserError, match="conditions row 1: a clinic didn't write this"):
        shelf.verify(doc)
    with pytest.raises(UserError, match="conditions row 2"):
        shelf.verify(doc, cond_0_said="clinician")
    rec = shelf.verify(doc, cond_0_said="clinician", cond_1_said="idea")
    assert [c["label"] for c in rec["conditions"]] == ["Asthma"]
    moved = rec["ideas"][-1]
    assert [i["label"] for i in rec["ideas"]] == ["zindlewort deficiency", "Glimmer syndrome"] and (moved["kind"], moved["raised_by"]) == ("cause", "self")
    assert (moved.get("line") is None) is pdf


def test_a_dropped_condition_needs_no_answer_and_an_unknown_answer_counts_as_none(shelf):
    doc = shelf.put("journal")
    with pytest.raises(UserError, match="conditions row 2"):
        shelf.verify(doc, cond_0_drop="on", cond_1_said="certainly")
    rec = shelf.verify(doc, cond_0_drop="on", cond_1_said="clinician")
    assert [c["label"] for c in rec["conditions"]] == ["Glimmer syndrome"]


def test_the_checks_follow_the_author_picked_on_the_form(shelf):
    doc = shelf.put("journal")
    form = {"doc_type": "other", "doc_date": "2025-03-14", "authored_by": "provider"}
    review.save_draft(shelf.root, "pa", doc, form)
    assert not {c for c in shelf.checks(doc) if c[2] == SAYS[ideas.WHO_DIAGNOSED]}
    review.save_draft(shelf.root, "pa", doc, form | {"authored_by": "ai"})
    assert ("allergies", 0, SAYS[ideas.NO_SPEAKERS]) in shelf.checks(doc) and ("conditions", 0, SAYS[ideas.WHO_DIAGNOSED]) in shelf.checks(doc)


def test_an_ai_chat_marks_where_its_advice_could_have_gone_and_nothing_the_owner_said_otherwise(shelf):
    reply = DOCS["chat"][1] | {"allergies": [{"line": 5, "substance": "nickel", "certainty": "suspected"}], "follow_ups": [{"line": 4, "text": "Ask about a quartz test."}],
                               "procedures": [{"line": 4, "name": "quartz test", "status": "planned"}, {"line": 2, "name": "knee brace", "status": "done"}]}
    doc = shelf.put("chat", reply=reply)
    marked = {(t, i) for t, i, said in shelf.checks(doc) if said == SAYS[ideas.AI_SUGGESTION]}
    assert marked == {("allergies", 0), ("follow_ups", 0), ("procedures", 0), ("med_mentions", 0)}
    assert not {c for c in shelf.checks(doc) if c[2] == SAYS[ideas.NO_SPEAKERS]}


@pytest.mark.parametrize("pdf", [False, True])
def test_a_chatbots_summary_has_every_row_marked(shelf, pdf):
    doc = shelf.put("summary", pdf)
    rows = {(g["table"], r["i"]) for g in shelf.screen(doc)["others"] for r in g["rows"]}
    assert {(t, i) for t, i, said in shelf.checks(doc) if said == SAYS[ideas.NO_SPEAKERS]} == rows and len(rows) == 3


def test_a_correction_doesnt_ask_again_who_diagnosed_what(shelf):
    doc = shelf.put("journal")
    shelf.verify(doc, cond_0_said="clinician", cond_1_said="idea")
    review.reopen(shelf.root, "pa", doc, "desktop")
    assert not {c for c in shelf.checks(doc) if c[2] == SAYS[ideas.WHO_DIAGNOSED]}
    assert [c["label"] for c in shelf.verify(doc, symp_0_status="resolved", symp_0_ended="2025-01")["conditions"]] == ["Asthma"]
    assert (shelf.verified(doc)["symptoms"][0]["ended"], shelf.verified(doc)["symptoms"][0]["onset"]) == ("2025-01", "March 2024")


def test_the_queue_counts_what_waits_for_the_owners_word(shelf):
    doc = shelf.put("journal")
    (item,) = [i for i in review.queue_items(shelf.root) if i["doc_id"] == doc]
    read = json.loads(review.staging_path(shelf.root, "pa", doc).read_text(encoding="utf-8"))["checks"]
    assert item["flagged"] == 2 + len(read) and shelf.screen(doc)["flagged"] >= 2


@pytest.mark.parametrize(("field", "bad"), [("symp_0_status", ""), ("symp_0_status", "better"), ("idea_0_raised_by", ""), ("idea_0_kind", "diagnosis"), ("allergy_0_certainty", "sure")])
def test_a_choice_outside_its_list_is_refused(shelf, field, bad):
    doc = shelf.put("journal")
    with pytest.raises(UserError, match="from its list"):
        shelf.verify(doc, cond_0_drop="on", cond_1_drop="on", **{field: bad})


def test_the_owner_can_clear_and_set_an_allergys_mark(shelf):
    rec = shelf.verify(shelf.put("journal"), cond_0_drop="on", cond_1_drop="on", allergy_0_certainty="")
    assert "certainty" not in rec["allergies"][0]


@pytest.mark.parametrize("field", ["idea_0_detail", "idea_0_label", "symp_0_course", "symp_0_treatment_tried"])
def test_an_identifier_typed_into_an_idea_or_a_symptom_is_refused(shelf, field):
    doc = shelf.put("journal")
    with pytest.raises(UserError, match="an identifier is in"):
        shelf.verify(doc, cond_0_drop="on", cond_1_drop="on", **{field: f"{OWNER} read it"})


def test_the_review_page_shows_the_choices(shelf):
    doc = shelf.put("journal")
    html = _client(shelf.fx).get(f"/review/pa/{doc}").text
    assert '<select name="cond-0-said"' in html and "Nobody has: move it to Ideas" in html
    for name in ("symp-0-status", "symp-0-ended", "symp-0-onset_partial", "idea-0-raised_by", "idea-0-ruled_out_by", "allergy-0-certainty"):
        assert f'name="{name}"' in html, name
    assert "Ideas, not facts" in html and "AI tools can't read them" in html
    letter = _client(shelf.fx).get(f"/review/pa/{shelf.put('letter')}").text
    assert "cond-0-said" not in letter


# ---- Ruled out -------------------------------------------------------------------------------------------------------

def test_only_a_clinicians_or_the_owners_word_can_go_on_the_ruled_out_list(shelf):
    doc = shelf.put("chat")
    shelf.verify(doc)
    offered = {r["i"]: r for t in rowdrop.page_model(shelf.root, "pa", doc)["tables"] if t["table"] == "ideas" for r in t["rows"] if r.get("rule_out")}
    assert list(offered) == [0]  # the nickel an AI both raised and ruled out has no button
    assert offered[0]["rule_out"] == {"label": "glimmer syndrome", "scope": "condition", "reason": "ruled out last year", "page": None, "lines": "4"}


@pytest.mark.parametrize(("by", "offers"), [("clinician", True), ("self", True), ("ai", False), ("web", False), ("other_person", False), ("", False)])
def test_who_ruled_it_out_decides_the_button(shelf, by, offers):
    doc = shelf.put("journal")
    shelf.verify(doc, cond_0_drop="on", cond_1_drop="on", idea_0_ruled_out_by=by)
    assert review.ruled_out(shelf.root, "pa", doc) is offers
    html = _client(shelf.fx).get(f"/review/pa/{doc}/rows").text
    assert ("Add to Ruled out" in html) is offers


@pytest.mark.parametrize("medicines", [("later",), ("keep",), ("yes",), ("yes", "undo", "later"), ("keep", "yes"), ("later", "later")])
def test_verifying_points_at_what_was_ruled_out_and_the_form_puts_it_on_the_list(shelf, medicines):
    """`medicines`: what the person does at each question about a medicine that comes between Verify and where they end up."""
    text, reply, _ = DOCS["chat"]  # it names a medicine that isn't on the list
    if len(medicines) == 2:  # and here a second one
        text = text.rstrip("\n") + "\nFamotidine 20 mg\n"
        reply = reply | {"med_mentions": [*reply["med_mentions"], {"line": len(text.splitlines()), "name_raw": "Famotidine", "dose_raw": "20 mg", "context": "med_list"}]}
    doc = shelf.put("chat", text=text, reply=reply)
    c = _client(shelf.fx)
    model = shelf.screen(doc)
    form = {"drawn_from": model["drawn_from"], "action": "verify", "authored_by": "ai", "doc_type": "other", "doc_date": "2025-03-14"}
    for g in model["others"]:
        for row in g["rows"]:
            form |= {f"{g['prefix']}-{row['i']}-{f}": v for f, v in row["values"].items()}
    r = c.post(f"/review/pa/{doc}", data=form, headers=POST)
    assert r.status_code == 303 and f"ruled=pa/{doc}" in r.headers["location"].replace("%2F", "/"), r.text[:400]
    where = r.headers["location"]
    page = c.get(where)
    pointer = f'<a href="/review/pa/{doc}/rows">Add it to your Ruled out list</a>'
    for does in medicines:
        while does == "undo" and page.status_code == 303:  # offered where the last answer led
            page = c.get(page.headers["location"])
        assert pointer in page.text and (does == "undo" or '<section id="medicine-question">' in page.text)
        if does == "later":
            page = c.get(unescape(re.search(r'<a [^>]*href="([^"]*)"[^>]*>Decide later</a>', page.text)[1]))
        else:
            action = {"yes": "reconcile_add", "keep": "reconcile_dismiss", "undo": "reconcile_undo"}[does]
            form = next(f for f in re.findall(r"<form.*?</form>", page.text, re.S) if f'value="{action}"' in f)
            inputs = "".join(t for t in re.findall(r"<input[^>]*>", form) if "checkbox" not in t)
            typed = dict(re.findall(r'<input[^>]*? name="([^"]*)"[^>]*? value="([^"]*)"', inputs)) | {"taking_now": "yes", "item_kind": "otc"}
            page = c.post(unescape(re.search(r'action="([^"]*)"', form)[1]), data={k: unescape(v) for k, v in typed.items()}, headers=POST)
            assert page.status_code == 303, re.findall(r"Not saved: [^<]*", page.text)
            page = c.get(page.headers["location"])
    while page.status_code == 303:
        page = c.get(page.headers["location"])
    assert "medicine-question" not in page.text
    assert f'<a href="/review/pa/{doc}/rows">Add it to your Ruled out list</a>' in page.text
    shelf.rebuild()
    rows = c.get(f"/review/pa/{doc}/rows").text
    fields = dict(re.findall(r'name="(action|scope|doc_id|lines|label|reason)"[^>]*? value="([^"]*)"', rows.split("Add to Ruled out", 1)[1].split("</form>", 1)[0]))
    assert fields == {"action": "rule_out", "scope": "condition", "doc_id": doc, "lines": "4", "label": "glimmer syndrome", "reason": "ruled out last year"}
    r = c.post("/possibilities/pa", data=fields | {"basis": "clinician_statement"}, headers=POST)
    assert r.status_code == 303, r.text[:600]
    log = [json.loads(line) for p in (shelf.root / "events" / "pa").rglob("*.jsonl") for line in p.read_text(encoding="utf-8").splitlines()]
    (added,) = [e for e in log if e["kind"] == "exclusion_added"]
    assert (added["label"], added["doc_id"]) == ("glimmer syndrome", doc)
    rows = c.get(f"/review/pa/{doc}/rows").text
    assert "Add to Ruled out" not in rows and "Ruled out list</a>" in rows


@pytest.mark.parametrize("ruled", ["pa/../../x", "https://example.org", "pa/<script>", "pz/zz"])
def test_the_pointer_takes_only_a_document(shelf, ruled):
    assert "Add it to your Ruled out list" not in _client(shelf.fx).get("/review", params={"ruled": ruled}).text


# ---- what agents and the brief get ------------------------------------------------------------------------------------

@pytest.fixture
def filed(shelf):
    """All four documents verified, beside an issue with everything a differential reads."""
    ids = {name: shelf.put(name) for name in DOCS}
    shelf.verify(ids["journal"], cond_0_said="clinician", cond_1_said="idea")
    shelf.verify(ids["chat"])
    shelf.verify(ids["summary"], cond_0_said="idea", proc_0_drop="on")
    shelf.verify(ids["letter"], note_0_text="Fatigue for six months.")  # a letter's own prose may name a guess; not what is tested here
    (shelf.root / "verified" / "pa" / "d0000000000000c1.json").write_text(json.dumps(LAB), encoding="utf-8")
    scenario(shelf.fx)
    shelf.rebuild()
    shelf.ids = ids
    return shelf


def _context(shelf):
    return evidence.context(shelf.fx.ctx.cache_db, shelf.root, ISSUE, today=TODAY)


def _told(shelf):
    """Every symptom the bundle holds: this issue's, and the others."""
    context = _context(shelf)
    return [*context["symptoms"]["listed"], *context["other_symptoms"]["listed"]]


def _none_of_the_guesses(text, but=()):
    low = text.casefold()
    assert not [g for g in GUESSES if g in low and g not in but]


def test_no_guess_reaches_an_agent_or_the_brief(filed):
    cache, scrub = filed.fx.ctx.cache_db, Scrubber([])
    context = _context(filed)
    _none_of_the_guesses(json.dumps(context))
    assert "ideas" not in context
    for name, doc in filed.ids.items():
        got = query.document(cache, doc, scrub)
        _none_of_the_guesses(json.dumps(got))
        assert got["ideas_not_shown"] == {"journal": 2, "chat": 4, "summary": 1, "letter": 1}[name] and "ideas" not in got
    for sql in ("SELECT * FROM ideas", "SELECT label FROM ideas"):
        with pytest.raises(UserError):
            query.run_query(cache, sql, scrub)
    conn = trends.open_cache(cache)
    conn.row_factory = None
    try:
        _none_of_the_guesses(brief.render_html(brief.assemble(conn, "pa", TODAY)))
    finally:
        conn.close()


def test_symptoms_reach_the_context_with_whose_account_they_are(filed):
    got = {s["title"]: s for s in _told(filed)}
    assert {t: s["authored_by"] for t, s in got.items()} == {"tingling in both feet": "self", "aching left knee": "ai", "headaches": "ai", "fatigue": "provider"}
    assert got["tingling in both feet"]["onset"] == "March 2024" and got["tingling in both feet"]["triggers"] == "a long walk"
    context = _context(filed)
    assert evidence.VERSION == 17 and not context["symptoms"]["listed"]  # nobody put one in this issue
    assert (context["symptoms"]["note"], context["other_symptoms"]["note"]) == (evidence.SYMPTOMS_NOTE, evidence.OTHER_SYMPTOMS_NOTE)


def test_the_ai_preview_is_what_doc_gives(filed):
    for doc in filed.ids.values():
        rec = filed.verified(doc)
        preview = review.ai_preview(filed.root, filed.fx.ctx.cache_db, "pa", doc)
        straight = review.ai_preview(filed.root, filed.fx.ctx.cache_db.with_suffix(".away"), "pa", doc)
        for got in (preview, straight):
            _none_of_the_guesses(got["json_text"])
            assert {h["name"] for h in got["hidden_fields"]} >= {"ideas"}
        assert len(rec["ideas"])


def test_an_ai_chat_kept_as_a_local_note_gives_agents_no_text(shelf):
    from diagnoser import extract, fixtures, inventory, sending
    from ideas_docs import CHAT

    path = shelf.fx.cfg.raw_roots["pa1"] / "kept.md"
    path.write_text(CHAT, encoding="utf-8", newline="\n")
    inventory.write(shelf.fx.cfg, inventory.scan(shelf.fx.cfg).inventory)
    doc = inventory.sha256_file(path)[:16]
    for author, hidden in (("ai", True), ("self", False)):
        sending.set_authors(shelf.root, {doc: author})
        review.staging_path(shelf.root, "pa", doc).unlink(missing_ok=True)
        review.verified_path(shelf.root, "pa", doc).unlink(missing_ok=True)
        extract.run_extract(shelf.fx.cfg, None, [doc], text_as_note=True, engine=fixtures._NoWordsEngine())
        review.verify(shelf.root, "pa", doc, {"doc_type": "other", "doc_date": "2025-03-14", "authored_by": author}, "desktop")
        shelf.rebuild()
        cache = shelf.fx.ctx.cache_db
        got = query.document(cache, doc, Scrubber([]))
        rows = query.run_query(cache, "SELECT text FROM notes", Scrubber([]))
        text = json.dumps([got, rows])
        assert ("glimmer" not in text) is hidden, author
        assert (got.get("notes_not_shown", 0) > 0) is hidden and ("notes" not in got or not got["notes"]) is hidden
        away = shelf.fx.ctx.cache_db.with_suffix(".away")
        for db in (cache, away):
            assert ("glimmer" not in json.dumps(review.ai_preview(shelf.root, db, "pa", doc))) is hidden


def _submit(shelf, ref, kind="lab", place=None, label="Synthetic finding", **more):
    out = submission(_context(shelf), label=label)
    out["hypotheses"][0]["evidence"][0] = {"direction": "for", "kind": kind, "ref": ref} | (place or {}) | more
    return differential_record.record(shelf.fx.ctx.cache_db, shelf.root, ISSUE, out)


def _symptom(shelf, title):
    return next(s for s in _told(shelf) if s["title"] == title)["ref"]


def test_a_symptom_told_to_an_ai_can_be_cited_and_the_chat_itself_cant(filed):
    run, _ = _submit(filed, _symptom(filed, "aching left knee"), "symptom")
    (kept,) = [e for e in run["hypotheses"][0]["evidence"] if e["direction"] == "for"]
    assert (kept["ref_table"], kept["doc_id"], kept["line"]) == ("symptoms", filed.ids["chat"], 2)
    for name in ("chat", "summary"):
        with pytest.raises(UserError, match="an AI wrote"):
            _submit(filed, f"documents/{filed.ids[name]}", place={"line": 2})


def test_another_issue_can_be_cited_and_a_closed_one_reads_as_closed(filed):
    old = {"issue_id": "is-0000000d"}
    events.append(filed.root, "pa", "laptop", events.new(issues.REPORTED, issue="Wrist ache", onset="2019-05", **old))
    events.append(filed.root, "pa", "laptop", events.new(issues.CLOSED, ended="2019-08", reason="only the owner reads this", **old))
    filed.rebuild()
    ref = "issues/is-0000000d"
    for kind in ("symptom", "owner_statement"):
        run, _ = _submit(filed, ref, kind)
        (kept,) = [e for e in run["hypotheses"][0]["evidence"] if e["direction"] == "for"]
        assert (kept["ref_table"], kept["ref_id"]) == ("issues", "is-0000000d")
    context = _context(filed)
    assert "only the owner reads this" not in json.dumps(context)
    assert possibilities._cited(ref, evidence.refs(context)) == "Wrist ache, since 2019-05, ended 2019-08, a closed issue"
    assert "Wrist ache, since 2019-05, ended 2019-08, a closed issue" in _client(filed.fx).get("/possibilities", params={"profile": "pa"}).text


def test_lines_an_idea_covers_are_no_evidence_and_the_rest_of_the_letter_is(filed):
    letter = f"documents/{filed.ids['letter']}"
    for place in ({"line": 2}, {"line": 1, "line_end": 3}):
        with pytest.raises(UserError, match="only somebody's idea"):
            _submit(filed, letter, place=place)
    assert _submit(filed, letter, place={"line": 4})
    assert _submit(filed, f"documents/{filed.ids['journal']}", place={"line": 2})
    with pytest.raises(UserError, match="only somebody's idea"):
        _submit(filed, f"documents/{filed.ids['journal']}", place={"line": 3})


def test_a_page_is_no_evidence_for_the_idea_it_holds(shelf):
    doc = shelf.put("letter", pdf=True)
    shelf.verify(doc)
    (shelf.root / "verified" / "pa" / "d0000000000000c1.json").write_text(json.dumps(LAB), encoding="utf-8")
    scenario(shelf.fx)
    shelf.rebuild()
    page = {"place": {"page": 1}}
    for named in ({"label": "Glimmer syndrome"}, {"label": "Early glimmer syndrome of the foot"}, {"note": "the letter names glimmer syndrome"}):
        with pytest.raises(UserError, match="only somebody's idea"):
            _submit(shelf, f"documents/{doc}", **page, **named)
    assert _submit(shelf, f"documents/{doc}", **page, note="the letter says the blood count was normal")


def test_the_page_words_a_cited_symptom_with_whose_account_it_is():
    row = {"title": "tingling in both feet", "body_site": "feet", "onset": "March 2024", "course": "worse at night", "authored_by": "ai"}
    assert possibilities._felt(row) == "tingling in both feet, feet, began March 2024, worse at night, from your note, written with an AI"
    assert possibilities._felt({"title": "fatigue", "ended": "2025", "authored_by": "provider"}) == "fatigue, ended 2025"


# ---- the brief -------------------------------------------------------------------------------------------------------

def _allergies(shelf, *docs):
    for n, rows in enumerate(docs, 1):
        doc_id = f"d0000000000000a{n}"
        (shelf.root / "verified" / "pa" / f"{doc_id}.json").write_text(json.dumps({
            "doc_id": doc_id, "source_kind": "digital", "doc_type": "other", "doc_date": "2025-03-14", "pages": 1, "revision": 1, "machine": "desktop",
            "verified_at": "2025-03-15T00:00:00Z", "allergies": [{"page": 1, "basis": "clinician"} | r for r in rows]}), encoding="utf-8")
    shelf.rebuild()
    conn = trends.open_cache(shelf.fx.ctx.cache_db)
    conn.row_factory = None
    try:
        s = brief.assemble(conn, "pa", TODAY)
        return [(r["substance"], r["certainty"]) for r in s["sections"]["allergies"]["rows"]], _text(brief.render_html(s))
    finally:
        conn.close()


def test_a_suspected_allergy_prints_marked_and_after_the_stated_ones(shelf):
    maybe = {"certainty": "suspected"}
    rows, html = _allergies(shelf, [{"substance": "Almonds"} | maybe, {"substance": "Walnuts"}])
    assert rows == [("Walnuts", None), ("Almonds", "suspected")]
    assert "Almonds (not confirmed)" in html and "Walnuts (not confirmed)" not in html


@pytest.mark.skipif(brief.find_edge() is None, reason="needs Microsoft Edge")
@pytest.mark.slow
def test_the_mark_prints_whole_beside_a_long_name_on_one_page_with_edge(shelf):
    names = [f"Synthetic {i} hydrochloride with an unusually long printed name" for i in range(5)]
    _allergies(shelf, [{"substance": n, "certainty": "suspected", "reaction": "rash and swelling of the hands"} for n in names])
    path, n = brief.render(shelf.fx.cfg, shelf.fx.ctx.cache_db, "pa", TODAY)
    with pymupdf.open(path) as doc:
        words = [w[4] for w in doc[0].get_text("words") if w[0] < 200]  # the Substance column
        printed = "".join("".join(words).split())
    assert n["brief_pages"] == 1 and printed.count("(notconfirmed)") == len(names)
    assert all("".join(name.split()) in printed for name in names)


def test_one_stated_in_one_document_and_suspected_in_another_shows_as_stated(shelf):
    maybe = {"certainty": "suspected"}
    rows, _ = _allergies(shelf, [{"substance": " tree  nuts"} | maybe, {"substance": "tree-nuts"} | maybe, {"substance": "Amoxi", "rxcui": "990"} | maybe, {"substance": "Latex"} | maybe],
                         [{"substance": "Tree nuts"}, {"substance": "Amoxicillin", "rxcui": "990"}])
    # One by its code, one by its name; a name spelled another way stays apart.
    assert rows == [("Amoxicillin; Amoxi", None), ("Tree nuts", None), ("Latex", "suspected"), ("tree-nuts", "suspected")]


def test_the_stated_allergies_come_first_and_none_is_left_out(shelf):
    n = 9
    rows, _ = _allergies(shelf, [{"substance": f"A{i}", "certainty": "suspected"} for i in range(n)] + [{"substance": f"Z{i}"} for i in range(n)])
    assert len(rows) == 2 * n and all(c is None for _, c in rows[:n])


# ---- FHIR ------------------------------------------------------------------------------------------------------------

def _import(shelf, bundle_json):
    (shelf.root / "inbox" / "records.json").write_text(json.dumps(bundle_json), encoding="utf-8")
    rep = fhir.run_import(shelf.root, "desktop", today="2026-11-30")
    (doc,) = [json.loads(p.read_text(encoding="utf-8")) for p in (shelf.root / "verified" / "pa").glob("*.json")]
    return rep, doc


def test_a_provisional_condition_is_an_idea_and_an_unconfirmed_allergy_a_suspected_one(shelf):
    rep, doc = _import(shelf, bundle())
    assert [c["label"] for c in doc["conditions"]] == ["Zindlewort syndrome"]
    (idea,) = doc["ideas"]
    assert (idea["kind"], idea["label"], idea["raised_by"]) == ("cause", "Glimmer syndrome", "clinician") and "icd10" not in idea
    assert [(a["substance"], a.get("certainty")) for a in doc["allergies"]] == [("penicillin", None), ("latex", "suspected")]
    assert rep.rows["ideas"] == 1 and "1 suspected condition(s) kept as ideas" in fhir.summary(rep)
    shelf.rebuild()
    got = query.document(shelf.fx.ctx.cache_db, doc["doc_id"], Scrubber([]))
    assert got["ideas_not_shown"] == 1 and "Glimmer" not in json.dumps(got)


@pytest.mark.parametrize("status", ["provisional", "differential", "unconfirmed"])
def test_each_status_that_says_suspected_makes_an_idea(shelf, status):
    b = fhir_bundle()
    for e in b["entry"]:
        if e["resource"]["resourceType"] == "Condition":
            e["resource"]["verificationStatus"] = {"coding": [{"code": status}]}
    _, doc = _import(shelf, b)
    assert not doc.get("conditions") and [i["label"] for i in doc["ideas"]] == ["Zindlewort syndrome"]


@pytest.mark.parametrize("status", [None, "confirmed"])
def test_a_condition_with_no_verification_counts_as_stated(shelf, status):
    b = fhir_bundle()
    for e in b["entry"]:
        if e["resource"]["resourceType"] == "Condition":
            e["resource"].pop("verificationStatus", None)
            if status:
                e["resource"]["verificationStatus"] = {"coding": [{"code": status}]}
    _, doc = _import(shelf, b)
    assert [c["label"] for c in doc["conditions"]] == ["Zindlewort syndrome"] and not doc.get("ideas")


# ---- everywhere else that lists what is on file ------------------------------------------------------------------------

def test_search_finds_an_idea_and_says_it_isnt_a_fact(filed):
    html = _client(filed.fx).post("/search", data={"q": "glimmer", "profile": "pa"}, headers=POST).text
    text = _text(html.split('id="search-ideas"', 1)[1])
    assert "not confirmed" in text and "raised by: An AI" in text and "ruled out by: A clinician" in text
    assert "not confirmed" in _text(_client(filed.fx).post("/search", data={"q": "walnuts", "profile": "pa"}, headers=POST).text)


def test_the_share_check_looks_for_symptoms_and_ideas(filed):
    terms = {t for _, t in share_check._health(filed.fx.ctx, share_check.Report("HEAD"))}
    assert {"tingling in both feet", "quartz test"} <= terms


@pytest.mark.parametrize("verified_first", [True, False])
def test_an_ai_chat_kept_as_a_note_and_then_read_still_gives_agents_no_text(shelf, verified_first):
    """The reading keeps the note's whole text beside its rows, under a section name the owner can change."""
    import dataclasses
    from types import SimpleNamespace

    from diagnoser import extract, fixtures, inventory, note_reading, sending, setup_page, transcribe
    from diagnoser.serve.results import read_note
    from ideas_docs import CHAT, CHAT_REPLY

    fx = shelf.fx
    path = fx.cfg.raw_roots["pa1"] / "kept.md"
    path.write_text(CHAT, encoding="utf-8", newline="\n")
    inventory.write(fx.cfg, inventory.scan(fx.cfg).inventory)
    sha = inventory.sha256_file(path)
    doc = sha[:16]
    sending.set_authors(shelf.root, {doc: "ai"})
    extract.run_extract(fx.cfg, None, [doc], text_as_note=True, engine=fixtures._NoWordsEngine())
    if verified_first:
        review.verify(shelf.root, "pa", doc, {"doc_type": "other", "doc_date": "2025-03-14", "authored_by": "ai"}, "desktop")
        shelf.rebuild()
    entry = inventory.Inventory.load(shelf.root / "private" / "inventory.json").entries[doc]
    shown = sending.outgoing(path, dataclasses.replace(entry, author="ai"), setup_page.personal_masker(shelf.root))
    sending.decide(shelf.root, doc, inventory.SEND, shown.mark, "ai")
    reply = transcribe.FakeTranscriber({sha: {"doc_type": "other", "doc_date": "2025-03-14"} | CHAT_REPLY})
    read_note(SimpleNamespace(ctx=fx.ctx), fx.cfg, note_reading.require(shelf.root, "pa", doc), reply)

    rec = shelf.verify(doc, note_0_section="My chat", reading=shelf.screen(doc)["reading"]["at"])
    assert "glimmer" in rec["notes"][0]["text"] and rec["notes"][0]["section"] == "My chat" and rec["symptoms"]
    shelf.rebuild()
    cache = fx.ctx.cache_db
    got = query.document(cache, doc, Scrubber([]))
    assert got["notes_not_shown"] == len(rec["notes"]) and got["ideas_not_shown"] and got["symptoms"] and "notes" not in got
    seen = [got, query.run_query(cache, "SELECT text FROM notes", Scrubber([]))]
    seen += [review.ai_preview(shelf.root, db, "pa", doc)["json_text"] for db in (cache, cache.with_suffix(".away"))]
    assert "glimmer" not in json.dumps(seen)


def test_a_condition_moved_to_ideas_keeps_its_status_and_onset():
    moved = ideas.from_condition({"line": 3, "label": "Glimmer", "status": "ruled out", "icd10": "K99.6", "onset": "2012"}, "provider")
    assert moved == {"line": 3, "kind": "cause", "label": "Glimmer", "raised_by": "clinician", "detail": "status: ruled out, since 2012"}
    assert "detail" not in ideas.from_condition({"label": "Glimmer", "status": None, "onset": " "}, "ai")


def test_the_brief_reads_a_cache_from_before_suspected_allergies(shelf):
    import sqlite3

    _allergies(shelf, [{"substance": "Almonds"}])
    conn = sqlite3.connect(shelf.fx.ctx.cache_db)
    try:
        conn.execute("ALTER TABLE allergies RENAME COLUMN certainty TO later")
        rows = brief.assemble(conn, "pa", TODAY)["sections"]["allergies"]["rows"]
    finally:
        conn.close()
    assert [(r["substance"], r["certainty"]) for r in rows] == [("Almonds", None)]


def test_a_pregnancy_told_as_a_symptom_or_an_idea_withholds_the_measurements_beside_it():
    vital = {"measurements": [{"kind": "vital_sign", "name": "Weight", "value_raw": "82"}]}
    assert not measurements.withheld(vital)
    for column in records.RECORD_COLUMNS["symptoms"]:
        told = {"symptoms": [{"title": "nausea"} | {column: "at 9 weeks pregnant"}]}
        assert measurements.withheld(vital | told) is (column not in ("status", "page", "line", "line_end")), column
    for column in ("label", "detail"):
        assert measurements.withheld(vital | {"ideas": [{"label": "tiredness"} | {column: "pregnancy"}]}), column


def test_the_timeline_counts_symptoms_and_ideas(filed):
    html = _text(_client(filed.fx).get("/trends").text)
    assert re.search(r"\+ 1 symptom\b", html) and re.search(r"\+ 4 ideas\b", html)


def test_a_rebuild_refuses_an_idea_or_a_symptom_with_a_gap(shelf):
    doc = shelf.put("letter")
    shelf.verify(doc)
    path = review.verified_path(shelf.root, "pa", doc)
    good = json.loads(path.read_text(encoding="utf-8"))
    for table, row, says in (("ideas", {"kind": "cause", "label": "x"}, "raised_by"), ("symptoms", {"title": "x"}, "status"), ("ideas", {"kind": "cause", "raised_by": "ai"}, "label"),
                             ("ideas", {"kind": "guess", "label": "x", "raised_by": "ai"}, "kind")):
        path.write_text(json.dumps(good | {table: [{"line": 1} | row]}), encoding="utf-8")
        with pytest.raises(UserError, match=says):
            shelf.rebuild()
