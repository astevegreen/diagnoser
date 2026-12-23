"""The guarded PubMed search for `/differential` (PLAN §6 M3, §3; the owner's rules of 8 Dec 2026).

No test reaches NCBI: the client's transport replays hand-written replies in E-utilities' documented JSON shape
(`esearch` and `esummary` with `retmode=json`), and a socket guard fails any test that tries.
"""

import json
import socket
from datetime import date, timedelta

import httpx
import pytest
from conftest import confirm_settings
from dx_scenario import ISSUE, TODAY, add_item, ago, put, rebuild, scenario, stamp
from test_differential_record import submission

from diagnoser import differential_record as rec
from diagnoser import events, evidence, issues, literature, possibilities, range_drafts, rxnorm
from diagnoser.errors import UserError
from diagnoser.fixtures import EMAIL, OWNER

ESEARCH = {
    "header": {"type": "esearch", "version": "0.3"},
    "esearchresult": {"count": "57", "retmax": "2", "retstart": "0", "idlist": ["31000001", "31000002"],
                      "translationset": [], "querytranslation": "synthetic"},
}
ESUMMARY = {
    "header": {"type": "esummary", "version": "0.3"},
    "result": {
        "uids": ["31000001", "31000002"],
        "31000001": {"uid": "31000001", "pubdate": "2019 Mar", "source": "J Synth Med", "title": "A synthetic study of glimmer findings."},
        "31000002": {"uid": "31000002", "pubdate": "2021", "source": "Synth Rev", "title": "Fakeprofen and glimmer: a synthetic review."},
    },
}


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    def refuse(*args, **kwargs):
        raise AssertionError("tried to open a network connection")

    # Not socket.connect: the page's test client makes a local socket pair on Windows.
    monkeypatch.setattr(socket, "create_connection", refuse)
    monkeypatch.setattr(socket, "getaddrinfo", refuse)


class Replay:
    """An httpx transport that answers like E-utilities and keeps every request it was sent."""

    def __init__(self, status=200, search=ESEARCH):
        self.requests: list[httpx.Request] = []
        self.status, self.search = status, search

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if self.status != 200:
            return httpx.Response(self.status)
        if request.url.path.endswith("/esearch.fcgi"):
            return httpx.Response(200, json=self.search)
        if request.url.path.endswith("/esummary.fcgi"):
            return httpx.Response(200, json=ESUMMARY)
        return httpx.Response(404)


def client(status=200, search=ESEARCH):
    rep = Replay(status, search)
    return literature.EUtilsClient(transport=httpx.MockTransport(rep)), rep


@pytest.fixture
def dx(fx):
    scenario(fx)
    rxnorm.store(fx.data_root, "Fakeprofen", [{"rxcui": "900001", "name": "fakeprofen"}], TODAY)  # as `import --refs` leaves it
    rebuild(fx)
    return fx


def bundle(fx, today=TODAY):
    return evidence.context(fx.ctx.cache_db, fx.data_root, ISSUE, today=today)


def search(fx, b, label="Synthetic glimmer finding", status=200, **parts):
    c, rep = client(status)
    got = literature.search(fx.data_root, "pa", ISSUE, b, literature.terms(b, label, root=fx.data_root, **parts), "desktop", c)
    return got, rep


# ---- what a query may hold ------------------------------------------------------------------


def test_a_query_is_built_from_the_context_names_only(dx):
    b = bundle(dx)
    parts = literature.terms(b, "Synthetic (glimmer) finding OR [tiab]*", ingredients=["Fakeprofen"], tests=["4548-4"],
                             root=dx.data_root)
    assert parts["ingredients"] == ["fakeprofen"] and parts["tests"] == ["Hemoglobin A1c"]  # the code's standard name
    assert parts["tests_left_out"] == parts["ingredients_left_out"] == 0
    # Lower case, so no word is an operator; no brackets, quotes or wildcards, so no field tag or group of the model's.
    assert literature.query(parts) == "(synthetic glimmer finding or tiab) AND (fakeprofen) AND (hemoglobin a1c)"


@pytest.mark.parametrize(("parts", "why"), [
    ({"label": ""}, "label"),
    ({"label": "Glimmer finding since 2024"}, "year or a date"),
    ({"label": "Glimmer finding from 3/12"}, "year or a date"),
    ({"label": "x" * 101}, "longer than"),
    ({"ingredients": ["Notamedicine"]}, "isn't one of the context's medication ingredients"),
    ({"ingredients": ["Fakeprofen"] * 4}, "at most 3"),
    ({"tests": ["Glucose"]}, "LOINC-coded lab tests"),
    ({"icd10": "Z99.9"}, "no condition in the context"),
])
def test_anything_outside_the_rules_is_refused(dx, parts, why):
    with pytest.raises(UserError, match=why):
        literature.terms(bundle(dx), root=dx.data_root, **({"label": "Synthetic glimmer finding"} | parts))


def _meds(*ingredients):
    return {"conditions": [], "labs": [], "medications": [{"ingredients": list(ingredients)}]}


def test_an_ingredient_goes_out_by_its_rxnorm_name_never_as_typed(tmp_path):
    rxnorm.store(tmp_path, "Zindle Brand Tabs", [{"rxcui": "900002", "name": "zindlamine"}])
    b = _meds({"name": "Zindle Brand Tabs", "rxcui": "900002"})
    for given in ("zindle brand tabs", "Zindlamine"):  # the context's name, or the RxNorm name
        parts = literature.terms(b, "Glimmer", ingredients=[given], root=tmp_path)
        assert (parts["ingredients"], parts["ingredients_left_out"]) == (["zindlamine"], 0)
    assert literature.query(parts) == "(glimmer) AND (zindlamine)"


@pytest.mark.parametrize("ing", [
    {"name": "Grandmas tonic from Riverside", "rxcui": None},  # typed, never resolved
    {"name": "Zindle Brand Tabs", "rxcui": "900002"},  # resolved, but its cache entry is gone
])
def test_an_ingredient_rxnorm_hasnt_named_is_left_out_and_counted(tmp_path, ing):
    parts = literature.terms(_meds(ing), "Glimmer", ingredients=[ing["name"]], root=tmp_path)
    assert (parts["ingredients"], parts["ingredients_left_out"]) == ([], 1)
    assert literature.query(parts) == "(glimmer)"


def test_without_the_cache_no_ingredient_is_sent(dx):
    parts = literature.terms(bundle(dx), "Glimmer", ingredients=["Fakeprofen"])
    assert (parts["ingredients"], parts["ingredients_left_out"]) == ([], 1)


def test_an_icd10_code_searches_by_the_name_the_records_give_it():
    b = {"conditions": [{"label": "Synthetic zindle condition", "icd10": "Z99.9"}], "medications": [], "labs": []}
    parts = literature.terms(b, "Glimmer finding", icd10="z999")
    assert parts["icd10_name"] == "Synthetic zindle condition"
    assert literature.query(parts) == "((glimmer finding) OR (synthetic zindle condition))"


@pytest.mark.parametrize(("name", "why"), [
    ("Examplitis, followed by Dr Exampleton at Riverside Clinic", "a comma, a bracket"),  # a clinician and a clinic
    ("Examplitis (Springfield)", "a comma, a bracket"),  # a town
    ("Examplitis seen by doctor exampleton at riverside", "longer than 6 words"),
    ("Examplitis " + "z" * 100, r"too long \(over 100 characters\)"),
    ("Examplitis since 2019", "year or a date"),
    ("Examplitis 3/12", "year or a date"),
    ("Examplitis; Riverside", "a comma, a bracket"),
    ("Exampl_itis", "a comma, a bracket"),
    ("12 34", "no letters"),
])
def test_a_records_condition_name_that_isnt_a_bare_name_is_refused(name, why):
    b = {"conditions": [{"label": name, "icd10": "Z99.9"}], "medications": [], "labs": []}
    with pytest.raises(UserError, match=why) as e:
        literature.terms(b, "Glimmer finding", icd10="Z99.9")
    assert "search by the label" in str(e.value) and name.casefold() not in str(e.value).casefold()  # never repeated
    assert literature.terms(b, "Glimmer finding")["icd10_name"] is None  # the label alone still searches


@pytest.mark.parametrize("name", ["Examplitis", "Crohn-like examplitis", "Examplin's type 2 zindle condition"])
def test_a_bare_records_condition_name_passes_the_label_checks(name):
    b = {"conditions": [{"label": name, "icd10": "Z99.9"}], "medications": [], "labs": []}
    assert literature.terms(b, "Glimmer finding", icd10="Z99.9")["icd10_name"] == name


def labs(*rows):
    """A bundle's `labs`, one test per (LOINC code, printed name), as `evidence` builds it."""
    return {"conditions": [], "medications": [], "labs": [{"test": loinc, "results": 1, "newest": [{"loinc": loinc, "analyte_raw": printed}]}
                                                          for loinc, printed in rows]}


def test_a_test_is_sent_by_its_codes_standard_name_never_as_the_records_print_it():
    b = labs(("4548-4", "HbA1c Riverside Lab, Springfield"), ("98979-8", "eGFR Examplin Clinic"), ("770-8", "Neut% (Exampleton)"))
    by_code = literature.terms(b, "Glimmer", tests=["4548-4", "98979-8", "770-8"])
    by_print = literature.terms(b, "Glimmer", tests=["hba1c riverside lab, springfield", "EGFR EXAMPLIN CLINIC", "Neut% (Exampleton)"])
    assert by_code["tests"] == by_print["tests"] == ["Hemoglobin A1c", "eGFR", "Neutrophils"]
    assert literature.terms(b, "Glimmer", tests=["Hemoglobin A1c", "eGFR (CKD-EPI 2021)"])["tests"] == ["Hemoglobin A1c", "eGFR"]
    term = literature.query(by_print)
    assert term == "(glimmer) AND (hemoglobin a1c) AND (egfr) AND (neutrophils)"
    assert not any(w in term for w in ("riverside", "springfield", "examplin", "exampleton", "clinic"))


def test_a_test_whose_code_has_no_standard_name_is_left_out_with_a_count():
    b = labs(("4548-4", "Hemoglobin A1c"), ("99999-1", "Zindlin at Riverside Lab"), ("99999-2", "Glimmerase"))
    parts = literature.terms(b, "Glimmer", tests=["4548-4", "Zindlin at Riverside Lab", "99999-2"])
    assert parts["tests"] == ["Hemoglobin A1c"] and parts["tests_left_out"] == 2
    assert literature.query(parts) == "(glimmer) AND (hemoglobin a1c)"
    assert literature.terms(b, "Glimmer", tests=["99999-1", "zindlin at riverside lab"])["tests_left_out"] == 1  # one test, two names
    with pytest.raises(UserError, match="LOINC-coded lab tests"):  # not in the context at all
        literature.terms(b, "Glimmer", tests=["Notatest"])


@pytest.mark.parametrize("loinc", sorted(range_drafts.NAMES))
def test_every_standard_name_can_go_in_a_query(loinc):
    name = literature.search_name(loinc)
    assert name and not literature._DATE_SHAPE.search(name) and literature._plain(name)
    assert literature.terms(labs((loinc, "Printed name")), "Glimmer", tests=[loinc])["tests"] == [name]


@pytest.mark.parametrize(
    ("loinc", "name"),
    [("30522-7", "C-reactive protein high sensitivity"), ("1988-5", "C-reactive protein"), ("13457-7", "LDL cholesterol calculated"),
     ("18262-6", "LDL cholesterol direct"), ("48642-3", "eGFR MDRD"), ("98979-8", "eGFR"), ("62292-8", "25-hydroxyvitamin D")],
)
def test_a_standard_name_keeps_a_qualifier_that_holds_no_number(loinc, name):
    assert literature.search_name(loinc) == name


def test_a_date_in_a_records_name_is_never_sent(dx):
    b = bundle(dx) | {"conditions": [{"label": "Synthetic zindle condition 2019", "icd10": "Z99.9"}]}
    c, rep = client()
    with pytest.raises(UserError, match="year or a date"):
        literature.search(dx.data_root, "pa", ISSUE, b, literature.terms(b, "Glimmer", icd10="Z99.9"), "desktop", c)
    assert rep.requests == [] and events.read(dx.data_root, literature.EVENT_KINDS) == []


@pytest.mark.parametrize("label", [OWNER, f"Glimmer {OWNER.split()[-1]}", f"Glimmer {EMAIL}"])
def test_a_query_with_anything_masked_is_never_sent(dx, label):
    b = bundle(dx)
    c, rep = client()
    with pytest.raises(UserError, match="name or an identifier"):
        literature.search(dx.data_root, "pa", ISSUE, b, literature.terms(b, label), "desktop", c)
    assert rep.requests == [] and events.read(dx.data_root, literature.EVENT_KINDS) == []


# ---- what leaves the machine, and what is recorded -------------------------------------------------


def test_a_search_sends_only_the_query_and_a_tool_name_and_is_recorded(dx):
    b = bundle(dx)
    got, rep = search(dx, b, ingredients=["Fakeprofen"])
    assert [r.url.path.rsplit("/", 1)[1] for r in rep.requests] == ["esearch.fcgi", "esummary.fcgi"]
    first, second = (dict(r.url.params) for r in rep.requests)
    assert first == {"db": "pubmed", "term": "(synthetic glimmer finding) AND (fakeprofen)", "retmax": "20", "retmode": "json",
                     "sort": "relevance", "tool": "diagnoser"}
    assert second == {"db": "pubmed", "id": "31000001,31000002", "retmode": "json", "tool": "diagnoser"}
    for r in rep.requests:  # no email, key, account or cookie
        assert not {"email", "api_key"} & set(r.url.params) and "cookie" not in r.headers
        assert r.headers["user-agent"] == "diagnoser"
    ((who, ev),) = events.read(dx.data_root, (literature.SEARCHED,))
    assert who == "pa" and ev["query"] == first["term"] and ev["pmids"] == ["31000001", "31000002"] and ev["count"] == 57
    assert (ev["issue_id"], ev["context_hash"], ev["sent"], ev["failed"]) == (ISSUE, b["context_hash"], True, False)
    assert got["papers"][1] == {"pmid": "31000002", "title": "Fakeprofen and glimmer: a synthetic review.", "journal": "Synth Rev", "year": "2021"}


def test_a_repeated_search_is_answered_from_the_cache_and_still_recorded(dx):
    b = bundle(dx)
    search(dx, b)
    got, rep = search(dx, b)
    assert rep.requests == [] and got["sent"] is False and got["pmids"] == ["31000001", "31000002"]
    assert len(events.read(dx.data_root, (literature.SEARCHED,))) == 2
    assert len(list((dx.data_root / "refcache" / "pubmed").glob("*.json"))) == 1


def test_an_old_cache_entry_is_asked_again(dx):
    b = bundle(dx)
    term = literature.query(literature.terms(b, "Synthetic glimmer finding"))
    old = (date.today() - timedelta(days=literature.CACHE_DAYS + 1)).isoformat()
    literature.store(dx.data_root, term, {"count": 1, "pmids": ["1"], "papers": {}}, old)
    _, rep = search(dx, b)
    assert len(rep.requests) == 2


def test_a_query_that_got_no_answer_is_recorded_as_sent(dx):
    got, rep = search(dx, bundle(dx), status=503)
    assert len(rep.requests) == 1 and (got["sent"], got["failed"], got["pmids"]) == (True, True, [])
    assert not (dx.data_root / "refcache" / "pubmed").exists()


def test_an_esearch_error_reply_is_no_answer():
    c, _ = client(search={"esearchresult": {"ERROR": "Invalid query"}})
    assert c.search("synthetic") is None


# ---- record-differential takes only papers from a search or from the owner -------------------------


def literature_evidence(b, pmid):
    out = submission(b)
    out["hypotheses"][0]["evidence"].append({"direction": "for", "kind": "literature", "pmid": pmid})
    return out


def test_a_run_cites_a_paper_its_search_returned_and_keeps_the_search(dx):
    b = bundle(dx)
    with pytest.raises(UserError, match="no recorded search"):
        rec.record(dx.ctx.cache_db, dx.data_root, ISSUE, literature_evidence(b, "31000002"))
    search(dx, b)
    run, _ = rec.record(dx.ctx.cache_db, dx.data_root, ISSUE, literature_evidence(b, "31000002"))
    assert (run["hypotheses"][0]["evidence"][-1]["pmid"], run["hypotheses"][0]["evidence"][-1]["found_by"]) == ("31000002", "search")
    ((s),) = run["searches"]
    assert s["query"] == "(synthetic glimmer finding)" and s["pmids"] == ["31000001", "31000002"]
    with pytest.raises(UserError, match="no recorded search"):  # returned nothing like it
        rec.record(dx.ctx.cache_db, dx.data_root, ISSUE, literature_evidence(b, "31000003"))


def test_a_search_on_another_bundle_or_issue_doesnt_count(dx):
    b = bundle(dx)
    put(dx, literature.SEARCHED, stamp(1), search_id="ls-" + "1" * 16, issue_id=ISSUE, context_hash="0" * 64, query="x", pmids=["31000002"])
    put(dx, literature.SEARCHED, stamp(1), search_id="ls-" + "2" * 16, issue_id="is-99999999", context_hash=b["context_hash"], query="x",
        pmids=["31000002"])
    put(dx, literature.GIVEN, stamp(1), issue_id="is-99999999", pmid="31000002")  # the owner gave it for another issue
    with pytest.raises(UserError, match="no recorded search"):
        rec.record(dx.ctx.cache_db, dx.data_root, ISSUE, literature_evidence(b, "31000002"))


@pytest.mark.parametrize(("key", "value", "why"), [("searches", {}, "`searches` isn't a list"), ("owner_papers", "1", "`owner_papers` isn't a list"),
                                                   ("searches", [{"query": "x"}], "search 1 has no query and PMIDs")])
def test_a_run_file_with_malformed_searches_is_refused(dx, key, value, why):
    from diagnoser import differentials as dxm

    run, _ = rec.record(dx.ctx.cache_db, dx.data_root, ISSUE, submission(bundle(dx)))
    dxm.check_run("pa", run["run_id"], run)
    with pytest.raises(UserError, match=why):
        dxm.check_run("pa", run["run_id"], run | {key: value})


# ---- the owner's papers, on the Issues page -----------------------------------------------------------


def test_the_owner_lists_and_removes_papers_on_the_issue(dx):
    act = lambda **form: issues.act(dx.data_root, "pa", {"issue_id": ISSUE} | form, "desktop")  # noqa: E731
    assert act(action="add_papers", pmids="PMID: 12345678, 23456789;12345678") == "papers_added"
    assert act(action="add_papers", pmids="12345678") == "unchanged"
    assert literature.owner_papers(dx.data_root, "pa") == {ISSUE: ["12345678", "23456789"]}
    assert act(action="remove_paper", pmid="12345678") == "paper_removed"
    assert literature.owner_papers(dx.data_root, "pa") == {ISSUE: ["23456789"]}
    for form, why in (({"action": "add_papers", "pmids": "12a"}, "number of up to nine digits"), ({"action": "add_papers", "pmids": " "}, "give a PubMed ID"),
                      ({"action": "remove_paper", "pmid": "12345678"}, "isn't on this issue's list"),
                      ({"action": "add_papers", "pmids": "1", "issue_id": "is-99999999"}, "isn't on this profile's list")):
        with pytest.raises(UserError, match=why):
            act(**form)
    b = bundle(dx)
    run, _ = rec.record(dx.ctx.cache_db, dx.data_root, ISSUE, literature_evidence(b, "23456789"))
    assert run["owner_papers"] == ["23456789"] and run["hypotheses"][0]["evidence"][-1]["found_by"] == "owner"
    with pytest.raises(UserError, match="no recorded search"):  # taken off the list
        rec.record(dx.ctx.cache_db, dx.data_root, ISSUE, literature_evidence(b, "12345678"))


def test_the_issues_page_lists_the_papers_and_takes_new_ones(dx):
    from test_possibilities import POST
    from test_possibilities import client as page_client

    c = page_client(dx)
    r = c.post("/issues/pa", data={"action": "add_papers", "issue_id": ISSUE, "pmids": "12345678"}, headers=POST)
    assert r.status_code == 303 and "msg=papers_added" in r.headers["location"]
    html = c.get("/issues?profile=pa").text
    assert "Papers you gave for a differential" in html and "PubMed 12345678" in html


# ---- the Possibilities page shows what left the machine --------------------------------------------


def test_the_page_shows_every_search_and_the_runs_that_used_them(dx):
    b = bundle(dx)
    search(dx, b, ingredients=["Fakeprofen"])
    run, _ = rec.record(dx.ctx.cache_db, dx.data_root, ISSUE, literature_evidence(b, "31000001"))
    search(dx, b)  # after the run: no run used it
    model = possibilities.page_model(dx.data_root, "pa")
    newest, oldest = model["searches"]
    assert oldest["query"] == "(synthetic glimmer finding) AND (fakeprofen)" and oldest["run_id"] == run["run_id"]
    assert newest["run_id"] is None and newest["issue"] == "Left zindle pain"
    (shown,) = model["runs"]
    assert [s["query"] for s in shown["searches"]] == [oldest["query"]]
    from test_possibilities import client as page_client
    from test_possibilities import section

    c = page_client(dx)
    sent = section(c, "pubmed")
    assert "(synthetic glimmer finding) AND (fakeprofen)" in sent and "31000001, 31000002" in sent and "no run recorded from it" in sent
    assert "PubMed 31000001, from a search below" in c.get("/possibilities?profile=pa").text


# ---- the command ------------------------------------------------------------------------------


def test_the_command_searches_from_the_context_it_names(dx, run, monkeypatch):
    rep = Replay()
    real = literature.EUtilsClient
    monkeypatch.setattr(literature, "EUtilsClient", lambda: real(transport=httpx.MockTransport(rep)))
    confirm_settings(dx)
    code, out, err = run(dx.ctx, "context", ISSUE)
    h = json.loads(out)["context_hash"]
    code, out, err = run(dx.ctx, "literature", ISSUE, "--context", h, "--label", "Synthetic glimmer finding", "--test", "TSH")
    assert code == 0, err
    got = json.loads(out)
    assert got["query"] == "(synthetic glimmer finding) AND (tsh)" and [p["pmid"] for p in got["papers"]] == ["31000001", "31000002"]
    assert got["tests_left_out"] == 0 and "left them out" not in err
    assert len(rep.requests) == 2
    code, out, err = run(dx.ctx, "literature", ISSUE, "--context", "f" * 64, "--label", "Synthetic glimmer finding")
    assert code == 2 and "run `context` again" in err and len(rep.requests) == 2
    code, out, err = run(dx.ctx, "literature", ISSUE, "--context", h, "--label", OWNER)
    assert code == 2 and "wasn't sent" in err and len(rep.requests) == 2 and OWNER not in out + err


def test_the_command_leaves_out_a_test_with_no_standard_name_and_says_so(dx, run, monkeypatch):
    rep = Replay()
    real = literature.EUtilsClient
    monkeypatch.setattr(literature, "EUtilsClient", lambda: real(transport=httpx.MockTransport(rep)))
    monkeypatch.delitem(range_drafts.NAMES, "3016-3")  # the scenario's TSH code, now with no standard name
    confirm_settings(dx)
    code, out, err = run(dx.ctx, "context", ISSUE)
    h = json.loads(out)["context_hash"]
    code, out, err = run(dx.ctx, "literature", ISSUE, "--context", h, "--label", "Synthetic glimmer finding", "--test", "TSH",
                         "--test", "4548-4")
    assert code == 0, err
    got = json.loads(out)
    assert got["query"] == "(synthetic glimmer finding) AND (hemoglobin a1c)" and got["tests_left_out"] == 1
    assert "1 test(s) have no standard name, so the search left them out." in err
    assert "tsh" not in (out + err).casefold() and "3016-3" not in out + err  # the name and code are never echoed


def test_the_command_sends_an_ingredient_by_its_rxnorm_name_and_counts_an_unresolved_one(dx, run, monkeypatch):
    add_item(dx, "it-000000a4", "Grandmas Zindle Tonic", ago(20))  # typed, never resolved
    rebuild(dx)
    rep = Replay()
    real = literature.EUtilsClient
    monkeypatch.setattr(literature, "EUtilsClient", lambda: real(transport=httpx.MockTransport(rep)))
    confirm_settings(dx)
    code, out, err = run(dx.ctx, "context", ISSUE)
    h = json.loads(out)["context_hash"]
    code, out, err = run(dx.ctx, "literature", ISSUE, "--context", h, "--label", "Synthetic glimmer finding",
                         "--ingredient", "Fakeprofen", "--ingredient", "Grandmas Zindle Tonic")
    assert code == 0, err
    got = json.loads(out)
    assert got["query"] == "(synthetic glimmer finding) AND (fakeprofen)" and got["ingredients_left_out"] == 1
    assert "1 ingredient(s) have no RxNorm name yet, so the search left them out" in err
    assert "tonic" not in (out + err).casefold() and all("tonic" not in str(r.url).casefold() for r in rep.requests)


def test_a_context_from_yesterday_still_names_its_bundle(dx):
    yesterday = (date.today() - timedelta(days=1)).isoformat()
    h = bundle(dx, yesterday)["context_hash"]
    token, b = literature.context_for(dx.ctx.cache_db, dx.data_root, ISSUE, h)
    assert token == "pa" and b["as_of"] == yesterday


def test_a_changed_sex_refuses_the_search_until_rebuild(dx):
    from dx_scenario import change_person

    given = evidence.context(dx.ctx.cache_db, dx.data_root, ISSUE)["context_hash"]
    change_person(dx, "sex", '"female"')
    with pytest.raises(UserError, match="birth date or sex"):
        literature.context_for(dx.ctx.cache_db, dx.data_root, ISSUE, given)
