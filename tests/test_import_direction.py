"""New code points one way (ARCHITECTURE 7.1), and the package file stays light (7.2).

The two lists below hold the imports that broke rule 7.1 when the tests were written (Dec 2026). They may only get
shorter: never add to them, and take a line out when its import is gone."""

import ast
from pathlib import Path

SRC = Path(__file__).resolve().parents[1] / "src" / "diagnoser"

# Imports that close a circle, module -> what it imports. Leave these out, and no module can be reached from itself.
# Names are short: `serve.app` is `diagnoser.serve.app`.
CLOSES_A_CIRCLE = {
    "backup": ["cli"],
    "brief_agent": ["brief"],
    "cli": ["serve.launcher", "setup_page"],
    "date_order": ["trust"],
    "date_settle": ["review"],
    "doclines": ["docx_lines", "html_lines"],
    "doctor": ["backup"],
    "extract": ["date_settle", "review", "sources"],
    "fhir": ["older_imports"],
    "inventory": ["long_texts", "not_mine"],
    "issues": ["evidence", "paper_diagnoses", "symptom_links"],
    "literature": ["differential_record", "evidence"],
    "medications": ["brief", "evidence", "issues", "paper_medicines", "phone"],
    "normalize": ["lab_names"],
    "note_reading": ["review"],
    "older_imports": ["allergy_log"],
    "pages": ["textdoc"],
    "paper_medicines": ["paper_diagnoses"],
    "phone_queue": ["phone"],
    "reconcile": ["paper_medicines"],
    "records": ["trust"],
    "reminders": ["phone"],
    "review_mask": ["not_mine"],
    "review_preview": ["query"],
    "review_queue": ["not_mine"],
    "review_save": ["not_mine", "paper_diagnoses", "paper_medicines"],
    "rowdrop": ["possibilities", "review", "symptom_links"],
    "safety_rules": ["issues", "medications"],
    "sending": ["review"],
    "serve.app": ["serve.backup_page", "serve.results", "serve.search", "serve.setup"],
    "serve.briefs": ["serve.app"],
    "serve.card": ["serve.app"],
    "serve.diaries": ["serve.app"],
    "serve.genome": ["serve.app"],
    "serve.lab_marks": ["serve.app"],
    "serve.missing": ["serve.app"],
    "serve.panels": ["serve.app"],
    "serve.paper_diagnoses": ["serve.app"],
    "serve.paper_meds": ["serve.app", "serve.paper_diagnoses"],
    "serve.possibilities": ["serve.app"],
    "serve.ranges": ["serve.app"],
    "serve.safety": ["serve.app"],
    "serve.share": ["serve.app"],
    "serve.spotcheck": ["serve.app"],
    "serve.timelines": ["serve.app"],
    "serve.tour": ["serve.app"],
    "serve.upkeep": ["serve.app"],
    "serve.whose": ["serve.app"],
    "set_ranges": ["rebuild"],
    "trends": ["followups"],
}
# The modules of the last layer (ARCHITECTURE, section 7), which may use `serve/`.
TOP_LAYER = {"cli", "setup_page", "setup_fixes", "setup_actions", "setup_reading", "setup_reading_test", "backup", "doctor", "page_restore"}
IMPORTS_SERVE = {"inventory": ["serve.tasks"]}  # a module of a layer above `serve/` in the table


def _modules() -> dict[str, Path]:
    """Each module by its short name; the package file is ""."""
    out = {}
    for path in SRC.rglob("*.py"):
        parts = path.relative_to(SRC).with_suffix("").parts
        out[".".join(parts[:-1] if parts[-1] == "__init__" else parts)] = path
    return out


def imports_of(source: str, name: str, known) -> set[str]:
    """The modules of ours that this one imports, by short name: at the top, inside functions and for type checking."""
    found = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            found |= {a.name for a in node.names}
        elif isinstance(node, ast.ImportFrom):
            package = ["diagnoser", *name.split(".")][:-node.level] if node.level else []
            base = ".".join([*package, *([node.module] if node.module else [])])
            found |= {f"{base}.{a.name}" for a in node.names} | {base}
    short = {f.removeprefix("diagnoser").removeprefix(".") for f in found if f.split(".")[0] == "diagnoser"}
    return (short & set(known)) - {name, ""}


def _graph() -> dict[str, set[str]]:
    modules = _modules()
    return {name: imports_of(path.read_text(encoding="utf-8"), name, modules) for name, path in modules.items()}


def _circles(graph: dict[str, set[str]]) -> list[list[str]]:
    """The groups of modules that can each be reached from the others (Tarjan)."""
    index, low, stack, out = {}, {}, [], []

    def visit(n):
        index[n] = low[n] = len(index)
        stack.append(n)
        for m in sorted(graph[n]):
            if m not in index:
                visit(m)
            if m in stack:
                low[n] = min(low[n], low[m])
        if low[n] == index[n]:
            group = stack[stack.index(n):]
            del stack[stack.index(n):]
            if len(group) > 1:
                out.append(sorted(group))

    for n in sorted(graph):
        if n not in index:
            visit(n)
    return out


def _reaches(graph: dict[str, set[str]], start: str, end: str) -> bool:
    seen, todo = {start}, [start]
    while todo:
        for m in graph[todo.pop()] - seen:
            seen.add(m)
            todo.append(m)
    return end in seen


def _without_listed(graph):
    return {n: ms - set(CLOSES_A_CIRCLE.get(n, ())) for n, ms in graph.items()}


def test_no_new_import_closes_a_circle():
    circles = _circles(_without_listed(_graph()))
    assert not circles, ("a new import closes a circle (ARCHITECTURE 7.1), inside a function too. Move what both modules need "
                         f"to a module above them. The modules in it: {circles}")


def test_the_list_of_circles_only_shrinks():
    graph = _graph()
    kept = _without_listed(graph)
    gone = [f"{n} -> {m}" for n, ms in CLOSES_A_CIRCLE.items() for m in ms if m not in graph.get(n, ()) or not _reaches(kept, m, n)]
    assert not gone, f"these no longer close a circle; take them out of CLOSES_A_CIRCLE: {gone}"
    assert sum(map(len, CLOSES_A_CIRCLE.values())) == 71, "the list may only get shorter; when it does, lower this number with it"


def test_nothing_below_the_page_imports_it():
    found = {n: sorted(m for m in ms if m.split(".")[0] == "serve") for n, ms in _graph().items()
             if n.split(".")[0] != "serve" and n not in TOP_LAYER}
    assert {n: ms for n, ms in found.items() if ms} == IMPORTS_SERVE, (
        "a module of a layer above it in the table imports `serve/` (ARCHITECTURE 7.1), or a listed one has stopped: then shorten IMPORTS_SERVE")


def test_every_way_of_importing_is_seen():
    known = {"", "a", "b", "serve", "serve.app", "serve.x"}
    source = "import diagnoser.a\nfrom diagnoser import b\ndef f():\n    from diagnoser.serve.app import y\n    from . import x\n"
    assert imports_of(source, "serve.z", known) == {"a", "b", "serve", "serve.app", "serve.x"}
    for path in SRC.rglob("*.py"):
        text = path.read_text(encoding="utf-8")
        assert "import_module" not in text and "__import__" not in text, f"{path.name} imports by a name these tests can't see"


def test_the_package_file_stays_light():
    """The guard loads it each time an agent uses a tool (ARCHITECTURE 7.2): a docstring and the version, nothing else."""
    first, *rest = ast.parse((SRC / "__init__.py").read_text(encoding="utf-8")).body
    assert isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant)
    assert [ast.unparse(n).split(" = ")[0] for n in rest] == ["__version__"]
    assert isinstance(rest[0].value, ast.Constant)
