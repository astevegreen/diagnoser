"""After Verify, the question whether to put the paper's tests on charts: the one Trends asks (`_not_charted.html`), for this paper's tests only.

It confirms nothing by itself. The press goes to `POST /mappings` like the one on Trends, with `then`, the page to come back to."""

from __future__ import annotations

import re

from diagnoser.layout import DOC_ID, PROFILE

_DOC = re.compile(rf"({PROFILE})/({DOC_ID})")
_THEN = re.compile(rf"/review(?:/{PROFILE}/{DOC_ID}(?:/medicines|/diagnoses)?)?")


def after_verify(state, cfg, raw: str, here: str = "/review") -> dict | None:
    """{"profile", "paper", "offers", "then"} for the paper just checked, `profile/doc_id`: its tests that wait for a yes. None when none
    does. `here` is the page that asks. The paper is saved by then and Trends asks too, so this never raises."""
    from diagnoser import mappings, normalize, trends

    m = _DOC.fullmatch(raw or "")
    if m is None or cfg is None or not cfg.data_root:
        return None
    try:
        conn = trends.open_cache(state.ctx.cache_db)
        if conn is None:
            return None
        try:
            suggested = mappings.page_model(cfg.data_root, conn)["suggested"]
            rows = trends.not_charted(conn, m.group(1), suggested, normalize.load_map(cfg.data_root), doc_id=m.group(2)) if suggested else []
        finally:
            conn.close()
    except Exception as exc:  # noqa: BLE001
        state.log(exc)
        return None
    used = {r["suggestion"]["key"] for r in rows if r["suggestion"]}
    offers = [s for s in suggested if s["key"] in used]
    return {"profile": m.group(1), "paper": raw, "offers": offers, "then": here} if offers else None


def then(raw: str) -> str:
    """The page to come back to after the press, or "" for anything but the ones that ask."""
    return raw if _THEN.fullmatch(raw or "") else ""
