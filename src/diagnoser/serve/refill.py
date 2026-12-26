"""A refused form, shown again with what was typed still in it.

A page with many forms (a check-in per issue, a stop per medicine) comes back from a refusal as it was first drawn, so what was
typed would be lost. `refill` finds the form that was sent in the finished page, by its address and its hidden fields, puts the
sent values back in its boxes, opens the sections it is folded into, and says inside it that nothing is lost.

The values go into this one answer only, never into an address, a log or a file, and every one is escaped. Hidden fields keep
what the page gave them: they name the thing the form is about.
"""

from __future__ import annotations

from html import escape
from html.parser import HTMLParser

from fastapi.responses import HTMLResponse

MARK = "<!--typed-again-->"  # where a template lets the link to the refilled form stand, beside the reason
HERE = "typed-again"
LINK = f' <a href="#{HERE}">What you typed is still there: go back to it</a>'
NOTE = f'<p class="banner warn" id="{HERE}" role="note">Not saved yet. What you typed is still here: put it right, then press the button again.</p>'
_LEFT_ALONE = ("hidden", "submit", "button", "reset", "image", "file", "password")


class _Forms(HTMLParser):
    """Every form of a page: where its tag ends, its hidden fields, its boxes, and the sections folded around it and its boxes."""

    def __init__(self, page: str):
        super().__init__(convert_charrefs=True)
        self.starts = [0]
        for line in page.split("\n"):
            self.starts.append(self.starts[-1] + len(line) + 1)
        self.forms: list[dict] = []
        self.form: dict | None = None
        self.folded: list[tuple[int, int, bool]] = []  # the open <details> around this point: their tags' place, and whether shown open
        self.select: str | None = None
        self.option: dict | None = None
        self.area: dict | None = None
        self.feed(page)
        self.close()

    def _at(self) -> int:
        line, col = self.getpos()
        return self.starts[line - 1] + col

    def handle_startendtag(self, tag, attrs):  # <input ... /> is an <input>
        self.handle_starttag(tag, attrs)

    def handle_starttag(self, tag, attrs):
        a, at = dict(attrs), self._at()
        end = at + len(self.get_starttag_text() or "")
        if tag == "details":
            self.folded.append((at, end, "open" in a))
        elif tag == "form":
            self.form = {"action": a.get("action") or "", "end": end, "hidden": {}, "boxes": [], "folded": list(self.folded)}
            self.forms.append(self.form)
        elif self.form is None:
            return
        elif tag == "input":
            if a.get("type") == "hidden":
                self.form["hidden"].setdefault(a.get("name") or "", a.get("value") or "")
            elif a.get("name") and a.get("type") not in _LEFT_ALONE:
                self._box(tag, a["name"], at, end, a)
        elif tag == "textarea" and a.get("name"):
            self.area = self._box(tag, a["name"], end, end, a)
        elif tag == "select":
            self.select = a.get("name")
        elif tag == "option" and self.select:
            self.option = self._box(tag, self.select, at, end, a) | {"text": ""}
            self.form["boxes"][-1] = self.option

    def _box(self, tag: str, name: str, at: int, end: int, attrs: dict) -> dict:
        box = {"tag": tag, "name": name, "at": at, "end": end, "attrs": attrs, "folded": list(self.folded)}
        self.form["boxes"].append(box)
        return box

    def handle_data(self, data):
        if self.option is not None:
            self.option["text"] += data

    def handle_endtag(self, tag):
        if tag == "details" and self.folded:
            self.folded.pop()
        elif tag == "form":
            self.form = None
        elif tag == "textarea" and self.area is not None:
            self.area["end"], self.area = self._at(), None
        elif tag == "option":
            self.option = None
        elif tag == "select":
            self.select = self.option = None


def _tag(name: str, attrs: dict) -> str:
    return f"<{name}{''.join(f' {k}' if v is None else f' {k}="{escape(v, quote=True)}"' for k, v in attrs.items())}>"


def _filled(box: dict, sent: dict[str, list[str]], offered: dict[str, set[str]]) -> str | None:
    """A box as it was sent: its new tag, or a text box's new text. None leaves it as the page drew it."""
    tag, name, a = box["tag"], box["name"], box["attrs"]
    got = sent.get(name)
    if tag == "textarea":
        # A browser drops the first line break of a text box, so one that was typed gets another before it.
        return None if got is None else ("\n" if got[0][:1] in "\r\n" else "") + escape(got[0], quote=False)
    if tag == "option":
        value = _value(box)
        if got is None or got[0] not in offered[name]:  # what was picked isn't offered any more
            return None
        a = {k: v for k, v in a.items() if k != "selected"} | ({"selected": None} if value == got[0] else {})
    elif a.get("type") in ("checkbox", "radio"):  # one that isn't ticked is never sent
        a = {k: v for k, v in a.items() if k != "checked"} | ({"checked": None} if (a.get("value") or "on") in (got or []) else {})
    elif got is None:
        return None
    else:
        a = a | {"value": got[0]}
    return _tag(tag, a)


def _value(box: dict) -> str:
    return box["attrs"]["value"] or "" if "value" in box["attrs"] else " ".join(box["text"].split())


def refill(page: str, action: str, form: dict, fill: bool = True) -> str:
    """`page` with the form sent to `action` holding what `form` holds. With no such form on it, or with nothing that may be
    shown again (an empty `form`), the page comes back as it was. `fill=False` is for a form its template has filled in itself."""
    sent = {k: [v] if isinstance(v, str) else [x for x in v if isinstance(x, str)] for k, v in form.items()}
    sent = {k: v for k, v in sent.items() if v}
    same = [f for f in _Forms(page).forms if f["action"].split("#")[0] == action
            and all(k in sent and v == sent[k][0] for k, v in f["hidden"].items() if not k.endswith("_was_partial"))] if sent else []
    if not same:
        return page.replace(MARK, "")
    found = max(same, key=lambda f: len({b["name"] for b in f["boxes"]} & set(sent)))
    edits: dict[tuple[int, int], str] = {(found["end"], found["end"]): NOTE}
    folded = set(found["folded"])
    if fill:
        offered: dict[str, set[str]] = {}
        for b in found["boxes"]:
            if b["tag"] == "option":
                offered.setdefault(b["name"], set()).add(_value(b))
        for b in found["boxes"]:
            new = _filled(b, sent, offered)
            if new is not None:
                edits[(b["at"], b["end"])] = new
            got = sent.get(b["name"]) or [""]
            ticks = b["attrs"].get("type") in ("checkbox", "radio")
            if b["tag"] != "option" and ((b["attrs"].get("value") or "on") in got if ticks else got[0].strip()):
                folded |= set(b["folded"])  # a box with words or a tick in it is never left folded away
    for at, end, shown in folded:
        if not shown:
            edits[(at, end)] = page[at : end - 1] + " open>"
    out, last = [], 0
    for (at, end), new in sorted(edits.items()):
        out += [page[last:at], new]
        last = end
    return "".join([*out, page[last:]]).replace(MARK, LINK, 1)


def answer(resp: HTMLResponse, action: str, form: dict, fill: bool = True) -> HTMLResponse:
    """The page that a refused save comes back on, with its own form still filled in."""
    page = refill(resp.body.decode("utf-8"), action, form, fill)
    headers = {k: v for k, v in resp.headers.items() if k not in ("content-length", "content-type")}
    return HTMLResponse(page, status_code=resp.status_code, headers=headers)
