# Diagnoser page: design system

The local page's look and layout, in one place. `src/diagnoser/serve/static/app.css` implements it;
`tests/test_visual_design.py` checks the parts that can drift (tokens in both schemes, contrast, no colours in templates).
Change a token here and in `app.css` together.

Direction: **clinical precision, calm luxury**. Neutral surfaces carry about 90% of the page; colour means
something (a status, the active profile, the one primary action) or it isn't there.

## 1. Audit (9 Dec 2026, before this system)

What made the page feel unfinished, worst first:

1. **The header is a wall of 18 links.** Four groups and a profile switcher wrap to two or three rows on every
   page, at every width; the current page is a small outlined pill among them. Nothing says where to start.
2. **Amber everywhere.** Setup progress, agent settings, the demo-data notice, medication confirmation and
   "files need a profile" are all full amber banners, stacked. When everything warns, nothing does, and a real
   red flag has to shout over them.
3. **Home is text, not a dashboard.** Each card answers its question in a sentence ("2 staged document(s) wait
   for you to verify them (1 for pa)") instead of a number with context, so scanning five cards means reading
   five paragraphs.
4. **Forms sit open.** Issues opens on a long check-in form (date, slider, chips, notes) above the issue
   summary; Medications ends in an always-open add form; Trends opens a close/dismiss form per follow-up.
   The thing you came to look at is below the thing you might do.
5. **Numbers don't line up.** Proportional digits in tables (trends, Garmin weeks, inventory totals),
   values without units or ranges in the same visual weight as labels.
6. **One-off styling.** Three input styles, buttons at 2px, 3px and 6px padding, borders at 1px and 2px,
   radii 4/6/8/10, and a review row that turns its whole fieldset amber when flagged.
7. **Repeated context.** Every profile page repeats "Profile: pa pb" under its title although the header
   already holds the switcher; the demo-data notice is a full banner on every page.
8. **Dark mode is a recolour, not a design**: the same layout with lighter text, flat greys, no elevation.

What works and stays: one stylesheet, no inline colours, light and dark in step, status classes
(`ok` `warn` `info` `fail`) from the server, the per-profile colour (it guards against reading the
wrong person's record), progressive enhancement (most pages run no script under a strict CSP).

## 2. Constraints that shape the system

- **No script on most pages.** The CSP is `default-src 'none'`; only Issues, Medications and Setup load
  `enhance.js`. Everything here works in HTML and CSS: the narrow-screen menu is a native popover
  (`popovertarget`), disclosures are `<details>`, the theme is a server-set `<meta name="color-scheme">`.
- **No web fonts, no libraries.** `font-src` is closed; the type is Segoe UI Variable (Windows 11), with system
  fallbacks.
- **Edge app window, often half a 1280px screen.** Layout breakpoints: 640px (one column), 960px (half
  screen), 1120px (sidebar).
- **Templates keep their ids, form fields and texts.** Tests and `enhance.js` read them; the redesign is in CSS,
  class names and markup structure.

## 3. Tokens

All colours are `light-dark()` pairs on `:root`, so one declaration carries both schemes and a scheme
override (section 6) needs no second block.

### Surfaces and ink

| Token | Light | Dark | Role |
|---|---|---|---|
| `--canvas` | `#F5F3EE` warm alabaster | `#111214` obsidian | page background |
| `--surface` | `#FCFBF8` | `#18191C` | cards, sidebar |
| `--surface-2` | `#EFECE6` | `#202125` | inputs, hover, insets |
| `--surface-3` | `#E6E2DA` | `#292A2F` | pressed, selected rows |
| `--line` | ink at 9% | white at 8% | hairline borders |
| `--line-strong` | ink at 16% | white at 14% | inputs, dividers that must read |
| `--ink` | `#1B1F24` slate | `#ECEAE5` soft white | body text |
| `--ink-2` | `#565C64` | `#A9A7A1` | secondary text, labels |
| `--ink-3` | `#62676E` | `#8D8B86` | placeholders, faint metadata |

### Accent (primary actions, links, focus, current page)

| Token | Light | Dark |
|---|---|---|
| `--accent` | `#2F5379` harbour slate | `#A6BFDC` |
| `--accent-hover` | `#25425F` | `#BDD0E7` |
| `--accent-soft` | `#E5EBF2` | `#1B2532` |
| `--on-accent` | `#F8F7F4` | `#0F1620` |

### Status (meaning only)

| Status | fg (text) | bg (tint) | solid (dots, bars, 3:1) | Use |
|---|---|---|---|---|
| `ok` sage | `#2C6548` / `#98CDAF` | `#E3EFE7` / `#14241B` | `#3F8A64` / `#6DAE8C` | confirmed, in range, done |
| `warn` amber | `#7A4B07` / `#E8C07A` | `#F7ECD6` / `#271F12` | `#B87A12` / `#D59E45` | due, waiting, watch |
| `fail` coral | `#9B3527` / `#F0A496` | `#F8E3DE` / `#2C1815` | `#C4513F` / `#DD7864` | red flag, overdue, error |
| `info` slate | `#2F5379` / `#A6BFDC` | `#E6ECF3` / `#172029` | the accent | neutral counts |

Every text pair meets WCAG AA (4.5:1) and solids meet 3:1 on `--surface`; the test computes it.

### Profile identity

Four slots (`data-profile-slot` 0 to 3): slate, mauve, spruce, clay. Shown as a 3px stripe on the
sidebar edge, the avatar, and the current-page marker. Identity, not status: never on a banner.

### Type

`--font-sans`: "Segoe UI Variable Text", "Segoe UI", system-ui. `--font-display`: "Segoe UI Variable Display"
for titles and KPI values. `--font-mono`: "Cascadia Mono", Consolas.

| Token | Size / line | Weight | Use |
|---|---|---|---|
| `--text-xs` | 12 / 16 | 600, +0.06em caps | overlines, group labels |
| `--text-sm` | 13 / 18 | 400 | metadata, hints, table secondary |
| `--text-base` | 15 / 22 | 400 | body |
| `--text-md` | 17 / 24 | 600 | section titles (h2) |
| `--text-lg` | 20 / 28 | 600 | card KPIs, h3 in long pages |
| `--text-xl` | 28 / 34 | 600, -0.015em | page title (h1) |
| `--text-kpi` | 34 / 38 | 600, -0.02em | dashboard figures |

Numbers are `tabular-nums` in tables, badges, KPIs, dates and inputs.

### Space, radius, elevation, motion

- Space, 8px grid with a 4px half step: `--space-1` 4, `--space-2` 8, `--space-3` 12, `--space-4` 16,
  `--space-5` 24, `--space-6` 32, `--space-7` 48, `--space-8` 64.
- Radius: `--radius-sm` 6 (inputs, chips), `--radius` 10 (cards), `--radius-lg` 14 (panels), `--radius-pill`.
- Elevation is tonal: canvas, then surface, then surface-2, each with a hairline. Shadow only on light
  surfaces (`--shadow-1`, barely there) and floating panels (`--shadow-overlay`).
- Motion: `--dur-fast` 150ms (hover, press), `--dur` 200ms (disclosures, menus), `--dur-slow` 250ms;
  `--ease` cubic-bezier(.2,.8,.2,1). All of it off under `prefers-reduced-motion`.

## 4. Components

One style each, by class, so templates only choose:

- **Buttons**: `button` (primary, accent fill), `.secondary` (hairline, ink text), `.ghost` (text only),
  `.danger` (coral outline), `a.btn-link` (a link that looks like a button). 36px tall (`--control-h`),
  30px in `form.inline`, 32px for `button.chip`; 34px and up on touch-sized screens.
- **Inputs**: one look for every `input`, `select`, `textarea`: surface-2 fill, strong hairline, 6px radius,
  accent focus ring. Labels above, hints in `--text-sm` ink-2. `fieldset` is a hairline box; `fieldset.checkin`
  is the tinted one a check-in sits in.
- **Cards**: `section`, `.dash-card`: surface, hairline, `--radius`, 24px padding (16 narrow).
- **Status**: `.badge.{ok,warn,info,fail,calm}` (pill, tint fill), `.banner.{...}` (tint, 3px leading rule in the
  solid colour, not a full border), `.dash-card.status-*` (a 2px top rule), `.dash-note.{ok,warn,fail}`
  (a status dot and coloured text, no box: the quiet note inside a card).
- **A banner links to the fix**: when a banner names a page or button, or a problem another page fixes, that text is a
  link straight to it (owner, 23 Dec 2026). Put text written elsewhere through the `linked` filter and add new page or
  button names to `PHRASES` in `serve/banner_links.py`; `tests/test_banner_links.py` fails on a
  template banner that names one of `PHRASES` as plain text, or shows one of its listed values unfiltered; add new
  values to that list.
- **Attention list**: `ul.attention` on Home, one row per thing that needs the owner (`.attention-dot.{fail,warn,info}`,
  `.attention-text`, `.attention-action`), most serious first. It replaces stacked banners. At the top it holds only
  what blocks something (disk encryption on a portable machine, unconfirmed agent settings); unfinished setup steps
  have their own row below the health cards.
- **Add new papers**: `section.add-papers` at the top of Home once a person exists, and the same button on Review
  (`_add_papers.html`). `.big` (44px at Normal) is for the one button that carries a person to the next step: this one,
  the confirm page's **Yes, read these papers**, and **Start reviewing**. Each page of that path has one clear next button.
- **Paper for the doctor** (owner, 26 Dec 2026): `section#doctor-paper` on Home, above Add new papers, for the active
  person: one `.big` link to Briefs, where the paper is made and printed, and a `.big.secondary` link to the card.
- **Large-print card** (`/card`, `serve/card.py`): `.large-card` with `ul.card-list` per section, never a table, so it
  reads on a phone and at Extra large. `.card-warn` is the brief's own line about something missing or unchecked, and it
  prints. It prints black on white in either appearance; `.no-print` is what stays on the screen.
- **A paper's medicines** (`paper_medicines.html`, `paper_medicine_form.html`): `.review.beside-list` puts the lines
  (two thirds) beside the list. Each line is a `details.issue` with its picture, then `.answer-list`, one full-width `.big`
  answer per row. No answer looks preferred, since the app has no opinion: none is primary and nothing is preselected.
  `.paper-words` is what was read, always under "As read from the paper". `fieldset.pick` holds radio rows of at least 44px.
  `dl.change` shows Now and After above the one primary button, which says the change in full; the paper's line and picture
  come below it there, so the button is in sight at a large zoom. A save that is refused because
  something changed since shows this page again, as it stands now, under the reason. On Home it is a calm `info` line, never a To do row.
- **A paper's diagnoses** (`paper_diagnoses.html`, `paper_diagnosis_form.html`): the step after its medicines, in the same layout and
  with the same rules. The picture reaches some lines above the diagnosis, for a heading such as "Family history", and is the whole
  page where the words stand more than once. "Add it to my issues" is there only while the picture or the note can be shown.
- **The lab's own marks** (`section.lab-marks` on Home, `.lab-marked` after Verify, `serve/lab_marks.py`): the owner's sentences, word
  for word, in the plain `info` tone or none. It has no `warn` or `fail` colour and no value, since the app judges nothing.
- **Optional setup steps** are `calm` ("Optional, can wait"), never `warn` or "Next step", and come after new papers and Review.
- **Loose ends**: `section.loose-ends` on Home, above the cards, for the active person (`serve/loose_ends.py`). It
  speaks about tasks, never about health: one row per health task first (`warn` dot), then a single
  "Records & setup: N pages need you" row (`info` dot) linking to `/records`. "Nothing waiting to be done today" (under the title "To do" when something is) shows only when the database is current and every source was read, with what was
  checked and when; otherwise the block lists what it couldn't check. A check added to it must fail into that list,
  never into zero.
- **Search**: `form.site-search` in the shell, for the active person (`serve/search.py`). It is a POST: the words never
  go in an address, a title or a log. The answer page has one `section.search-group` per kind with a `.search-hits`
  list: title link, date, the fields that matched with `mark.hit`, then the source. Links land on an element id (a
  table row, a list item) that `:target` tints. "Nothing found" shows only when every source was read and nothing
  waits to be read in; a source added to it must fail into "Couldn't search everything", never into zero hits.
- **Flare check**: `section.flare-check` above an issue's check-ins, once the owner accepted the rule (`flare.py`): one
  `.med-card` per check, never a joined verdict. `warn` when a check is met or entries couldn't be read, `info` when it
  can't tell, `calm` otherwise; never `ok`, since a calm score is no all-clear.
- **KPI**: `.kpi-line`, whose first `strong` is the figure in `--text-kpi` and whose text is its context
  ("1 item currently taken"); `.kpi` for a bare figure.
- **Segmented**: `.segmented`, a pill of two or three choices: `button`s with `aria-pressed` (the appearance
  control), or plain links with `aria-current` when the choice is a view in the URL (Trends' range view). The links are in a
  `nav`, which wraps when they don't fit on one line (Trends' vital signs on a phone).
- **Toolbar**: `.toolbar` above a list: where things stand (`.toolbar-progress`) on the left, the action on the right.
- **Empty state**: `.empty-state` (`.ok` when empty is good news): a dot, `.empty-state-title`, and one line on what
  would fill it. For "nothing here yet", not for an error.
- **Disclosure**: every `details > summary` gets a chevron that rotates and content that slides
  (`::details-content`, `interpolate-size`). Variants: `details.issue` (one row per issue or reconcile item),
  `details.more-fields` (the optional half of a form), `details.sub` (a secondary action inside an item),
  `.med-card` (a boxed per-item action).
- **Lists**: `.med-list` (hairline rows, checkbox, name, dose), `.form-actions` (a button and its hint on one line).
- **Tables**: hairline rows, `--text-sm` caps headers in ink-2, tabular digits, hover row tint, scroll inside the card.
- **Page head**: `header.page-head` holds the h1 and, on the main pages, one `.page-lede` line saying what the
  page is for. The back link, when there is one, sits above the h1.

## 5. Shell and navigation

- **Wide (1120px and up)**: a 256px sidebar (`header.site-header`) with the brand, the profile card
  (avatar, name, token, switch buttons), the search box, the grouped nav and the appearance control; content to the right.
- **Narrower**: a slim top bar (brand, profile, Menu button) with the search box on a second row. Menu opens the same `<nav>` as a native
  popover panel (no script: `popovertarget`), in two columns from 600px. One nav tree at every width.
- **The sidebar holds what the owner reads; the upkeep is one link away**:
  - Home: Home
  - Health (your health): Issues, Medications, Trends, Briefs, Possibilities, Garmin, Genome. Garmin and Genome
    show only for a person the database holds that data for (both when it can't be read); their addresses always work.
  - **Records & setup** (`/records`): one link, with the number of listed pages that need something (`.nav-count`)
    and "couldn't check" (`.nav-unchecked`) when a read failed. Never a mode or a setting: everyone sees the same.
- **Records & setup** (`.upkeep-list`) lists every other `NAV_GROUPS` page (Review, Spot-check, Duplicates,
  Inventory, Setup, LOINC map, Set ranges, Panel names, Safety rules, Source map, Phone queue, Share check), in three groups:
  New paperwork, Matching and decisions, Set-up and sharing. Each row has one plain line on what the page is for
  and whether it needs anything now; in a group, what needs something comes first. A failed read says "couldn't
  check", never "nothing waiting". Each listed page has `.upkeep-back`, a link back to the list, above its title.
- The current page: the profile's tint, a 3px bar in the profile colour and `aria-current="page"` (not colour alone).
  On an upkeep page the same marks sit on Records & setup, with `aria-current="true"`.
- The profile switcher in the shell is the only one; pages no longer repeat a "Profile: pa pb" line.
- The demo-data notice stays on each page as a quiet dashed strip with a "Demo" tag; real banners keep their meaning.

## 6. Theme

Follows Windows by default. The appearance control (sidebar foot, and in the narrow menu) offers
Auto, Light and Dark; it posts to `/settings/theme`, which stores `light` or `dark` in a cookie (or clears it for
Auto) and returns to the same page. The server writes the choice into `<meta name="color-scheme">`, and
`:root:has(meta[name=color-scheme][content=dark])` sets `color-scheme`, so every `light-dark()` follows.
No script, no flash.

**Text size** sits under Appearance in the same place: Normal, Large and Extra large. It posts to
`/settings/text-size`, which stores `large` or `xlarge` in the `diagnoser_text_size` cookie (or clears it for Normal).
The server writes `<meta name="diagnoser-text-size">`, and `app.css` raises the root font size to 118.75% or 137.5%
(screen only, so paper is unchanged). So size type, controls and columns that hold text in `rem`, never `px`. Chart
pages scale Plotly's text and the head above the plot (`trends.TEXT_SCALES`). The brief's preview and PDF are the
printed sheet and don't change.

Pages without the shell (the closed page, errors, Stopped) take the pick too: `_closed` passes it as `theme`.
The Plotly chart pages open in their own tab without `app.css`; `trends.chart_css` sets Plotly's text, grid and
background colours over its own: the light set, then the dark set always (Dark), never (Light), or under
`prefers-color-scheme: dark` (Auto). Each chart route reads the cookie and writes the same
`<meta name="color-scheme">`. The charts use this palette's canvas, ink and hairline values.
Below 1120 px the issue timeline lays itself out again (`issue_timeline_phone`): each row's name sits above its row,
titles, notes and hover text are wrapped, and markers of one row that would cover each other sit one under the other.
A chart's set-range view adds a head above the plot (`trends.view_header`): a two-way switch of plain links and,
while the database lacks a set-range decision, a warn banner; `trends.header_css` styles it from copies of these
tokens (`_HEAD_LIGHT`, `_HEAD_DARK`).

## 7. Adding a page or a section

- Extend `base.html`; put the h1 in `<header class="page-head">` with a `.page-lede` if the page's purpose isn't obvious.
- Use the components above by class. A new colour means a new token pair in section 3 and in
  `tests/test_visual_design.py`'s contrast list; never a hex value in a template.
- Put the summary first and the forms behind `<details>`; show an `.empty-state` when there is nothing yet.
- Status comes from the server as `ok` / `warn` / `info` / `fail`; the stylesheet decides how it looks.
- A new upkeep page is one more link in a `NAV_GROUPS` group outside `SIDEBAR_GROUPS`, with its line (and, if
  things can wait there, its check) in `PAGES` in `serve/upkeep.py`.
- A new sidebar or upkeep page goes in the guided tour or in its `[skip]` list (`docs/tour.md`); an element a tour step points at
  keeps its `{{ tour("name") }}` marker through a redesign.
