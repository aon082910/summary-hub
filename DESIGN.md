# Summary-Hub design rules

Read this before you change the page templates or the CSS in `src/summary_hub/web.py` (the `BASE` template holds all the styles). It is short on purpose. If a change needs something this file does not cover, add the rule here first, then build it.

## Reference

**Readwise Reader** (readwise.io/read, the read-it-later and highlighting app). Reader is the best-known app for turning videos, articles and books into notes you keep, and Summary-Hub does the same job with AI summaries. Values below come from readwise.io/read (read 2026-12-20: Charter headings over an Inter-style sans body, 8px cards, 18px pill buttons, near-black `#10161d` buttons and dark surfaces `#151c23` / `#2a353f`). Summary-Hub should feel like that:

- A quiet left sidebar listing the sections. The current one has a soft gray fill and bold text.
- A white reading page. Titles in a serif (Charter, then Georgia), body in the system sans.
- Notes read like a book page: 17px serif text, about 40em wide, generous line height.
- Few boxes: white cards with a thin line and 8px corners, no shadow.
- Pill buttons. The main one is near-black; quiet ones have no fill.
- Light blue only as a small mark (the current sidebar item's edge, the brand dot), never for text.
- A dark theme that follows the system, built from Reader's own dark surfaces.

What we change on purpose:

- System fonts only; Charter is used only when the computer has it (Georgia and the system serif after it).
- Links and focus use one blue (`#2f5bd3` light, `#8fb0ff` dark). The mark color is a lighter blue of our own; Reader's salmon is not used.
- On a phone the sidebar becomes a wrapping row of links above the page.
- No Readwise logo, main color or wording.

## Colors

| Token | Light | Dark | Use |
|---|---|---|---|
| `--bg` | `#ffffff` | `#10161d` | Page. |
| `--side` | `#f7f7f8` | `#151c23` | Sidebar. |
| `--card` | `#ffffff` | `#1a222b` | Cards. |
| `--soft` | `#f2f3f5` | `#222c36` | Hover, stats, code, current sidebar item. |
| `--line` | `#e6e7ea` | `#2a353f` | Lines. |
| `--control` | `#8b9099` | `#6b7785` | Lines around inputs. |
| `--ink` | `#1b1f24` | `#e8eaed` | Text. |
| `--muted` | `#5f6670` | `#9aa5b1` | Meta, labels. |
| `--accent` | `#2f5bd3` | `#8fb0ff` | Links, current tab text, focus. |
| `--solid` / `--solid-ink` | `#10161d` / `#ffffff` | `#e8eaed` / `#10161d` | Main button. |
| `--brand` | `#5b8def` | `#5b8def` | Small marks only. |
| `--ok` | `#1a7f4b` | `#6fcf97` | Done, running. |
| `--bad` | `#b42318` | `#f28b82` | Failed, delete. |

## Fonts

- Body: `system-ui, -apple-system, "Segoe UI", Roboto, sans-serif`, 15px, line height 1.5.
- Titles: `Charter, "Bitstream Charter", Georgia, "Times New Roman", serif`, weight 600. Page title 26px, card title 18px.
- Note text (`.md`): the title serif at 17px, line height 1.7, max 40em.
- Code: `ui-monospace, Consolas, monospace`, 13px.
- Brand name in the sidebar: the title serif, 18px.

## Spacing and shape

- Base unit 8px. Page padding 32px (16px on a phone). 16px between cards.
- Corners: 999px buttons; 6px inputs, sidebar items, stats; 8px cards.
- No shadows.
- Sidebar 220px.

## Panels

- `.card`: `--card`, 1px `--line`, 8px corners, 20px padding.
- `.stat`: `--soft` fill, 6px corners; label `--muted` 13px, figure 20px 600.
- `.msg`: `--soft` fill with a 3px `--brand` left edge.

## Tables

- No stripes. 1px `--line` under each row. Header 13px 500 `--muted`.

## Forms and buttons

- Inputs: `--bg` fill, 1px `--control`, 6px corners. Focus 2px `--accent` outline.
- `button`: pill, `--solid` fill, `--solid-ink` text, weight 500.
- `button.plain`: no fill, `--ink` text, 1px `--line`.
- `button.danger`: `--bad` fill, white text in light, `--bg` text in dark.

## Tags

- Status words are colored text only (`.ok`, `.bad`, `.muted`).

## Words in the UI

- Sentence case ("Recent items", "Add links", "Log out").

## Do not

- Do not load fonts or scripts from outside.
- Do not use `--brand` for text.
- Do not use shadows or stripes.
- Do not hard-code colors in rules; use the tokens.
