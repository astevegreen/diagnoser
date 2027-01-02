# The guided tour

The tour walks a new user through the page, on the demo data only. It starts with a quick look at Setup, then
follows one made-up problem from start to finish: a check-in, the issue's timeline, the medicines, the test
results, the possibilities, and the brief. Most steps ask the reader to do the real action, and the tour moves
on when the server sees it succeed.

How it's reached:
- On the real page, Home offers it once per profile, and **Take the tour** on Home leads to `/tour` at any time.
  **Open the tour** starts a second window on fresh demo data (`serve --fixtures --tour`); the real window and
  its records are never part of it.
- On the demo, `uv run diagnoser serve --fixtures --tour` opens straight at it. Every start rebuilds the demo
  data, so the tour always begins from the same records.

## Where things live

| What | Where |
| --- | --- |
| Every word the tour says, the order, and what each step waits for | `src/diagnoser/serve/tour_steps.toml` |
| What a step points at | a marker in the page's template: `{{ tour("name") }}` |
| The engine: steps, progress, the panel's data | `src/diagnoser/serve/tour.py`; the routes in `tour_page.py` |
| The panel | `templates/_tour.html` (drawn by `base.html` on every page while a tour runs) |
| The start page | `templates/tour.html` |
| Scrolling to the marked element | `static/tour.js` (the server decides everything else) |
| The look | `static/app.css`, section 16b |
| The tests | `tests/test_tour.py` |

## Changing the tour

**Change what a step says:** edit its `text`, `title`, `do` or `done` in `tour_steps.toml`. `**bold**` marks a
button or a label; a blank line starts a paragraph. No code changes.

**Add a step:** add a `[[chapter.step]]` where it belongs, with a new `key`, the `page` it happens on, and a
`target`. If the target is new, put `{{ tour("the-name") }}` on the element in the page's template (inside a loop,
only on the first item: `{% if loop.first %} {{ tour("the-name") }}{% endif %}`). For a step that waits, add `do`
and `wait`; for a form with choices, `fill` gives the value the test picks.

**Reorder or remove steps:** move or delete their blocks. Remove a marker no step uses any more; the tests flag
it.

**A page changed:** run `uv run pytest tests/test_tour.py`. A failure names the step and what broke:
- "has no marker": the element lost its `{{ tour(...) }}`. Put it on whatever now does that job.
- "nothing inside the marker makes the request it waits for": the form or link moved out of the marker, or its
  action changed. Move the marker or update the step's `wait`.
- "its action answered 4xx": the form now needs a value the test doesn't give. Add it to the step's `fill`.

**A page joins the sidebar or Records & setup** (`NAV_GROUPS` in `serve/nav_pages.py`): the tests fail until it is
either in the tour (a step on it) or in `[skip]` with a reason. Removing a page asks the same of `[skip]`. An
upkeep page also needs its line in `PAGES` (`serve/upkeep.py`).

**Medical wording:** a step that says what something on the page shows about health gets `medical = true`. The
tour says how to use a page, never what a result means; the owner approves the wording of `medical` steps before
it ships (AGENTS.md, What waits on the owner).

## How a step ends

- A step without `wait` ends on **Next**.
- A `GET` wait ends when the reader opens a matching page (the page they land on already shows the next step).
- A `POST` wait ends when the page accepts the form (a redirect); a refused form (422) leaves the step where it is.
- **Skip this step** moves on without the action; **Back** goes one step back; **Leave the tour** ends it.
- The panel posts the step it shows; a panel left open on an older step, in another window, moves nothing.

Paths in `wait` are globs, and `{profile}` stands for the tour's profile (`pa`, the made-up person with the
story). `form` lists the fields the request must carry, such as `action = "checkin"`.

## Security

On the real page the tour's routes start, move and show nothing: only the offer (**Hide this**), `/tour` and the launch
answer there, and **Leave the tour** only clears a tour that never runs. On the demo, while a tour runs, HTML
pages allow one script from the page's own origin (`TOUR_CSP`, with the script's hash in the page); the real
page's policy never changes.
