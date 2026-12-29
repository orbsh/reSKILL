# ADR 0013: Navigation centre hosts an activity strip over a tiles feed

English | [简体中文](0013-activity-strip.zh-CN.md)

- Status: Accepted (2026-12-28); feed, layout strip and jobs publisher landed 2026-12-28; executor publisher awaits ADR 0012
- Scope: the layout header's centre `status` zone, the activity feed API, the `jobs` and `executor` status items, their dedicated pages, hover detail panels, and id colour generation

## Context

The layout header already has three zones: `nav` on the left, `status` in the middle, `profile` on the right. The centre zone is a flexible `1fr` area and is mostly empty. Background jobs and executor operations need a compact, always-visible indication of what is running without occupying the page or pushing the header links apart.

Extensions must be able to contribute activity information without the layout knowing their domain. The layout must still control the visual budget: a status indicator cannot be a wide text block that consumes the header. The strip needs stable per-item colours, a breathing state while active, and a hover/focus detail panel that updates dynamically. The same detail must also be available on the dedicated pages (`/jobs` as the kanban board and `/executor` for machine connections), so the strip is a view, not a second data store.

Lazy loading details only on hover was considered and rejected: hover is transient, a request on first hover adds latency, leaving and returning loses state, and a reconnect or restored DOM has no reliable record of what was open. The status feed must carry enough summary data to render immediately; large payloads belong on the dedicated pages or behind a revisioned fetch.

## Decision

1. **The layout owns a status feed and its centre strip.** A new per-app contribution table (`reskill/ext/activity.py`, the same table shape as `chat_ui.py`) holds `ActivityItem`s published by extensions. It is in-memory and carries current state only; jobs and executor stores remain the durable sources. The layout reads the feed for the current connection's user and renders the centre zone; extensions never write the layout's slot directly.

2. **The feed API is publish/remove by stable key.** Extensions call `api.activity.set(item)` and `api.activity.remove(key)`. `ActivityItem` carries `key`, `kind`, `owner_id`, an optional small `glyph` or fluxen `preset` icon, `active` (semantic state), a `detail` builder (node or callable), an optional `href` and an ordering hint. `owner_id` is filtered per connection so a user never sees another user's jobs or executor state; `owner_id=None` is reserved for deployment-global items. Updating a key replaces that item; it does not append a new one.

3. **The strip renders as a `tiles` list of fixed-footprint rows.** The strip uses `tiles` with a list `source` slot and an `items` row template (`dir="row"`) so items have keys and support append/remove/patch. Each row is a fixed compact cell (about 24px) carrying only a small glyph/dot; it carries no long text. The strip takes the remaining centre-zone width with inline padding on both sides and fills left-to-right, so appending a row never shifts the rows already there (an odd-to-even count change does not jump). Layout CSS caps the strip width and the visible item count (with an overflow summary when needed). `tiles`' `overflow` axis is not content clipping; any clipping/truncation rule lives on the product CSS or row template.

4. **The hover panel lives outside any clipped strip container.** A detail panel nested inside a `tiles` root with `overflow: hidden` would be clipped. The layout renders the hover/focus detail as a layout-level overlay outside the clipped strip, showing the current item's `detail`; it updates in place when the feed changes and stays mounted while hidden so dynamic content does not reset on mouse leave. The first version uses the layout's own hover/focus overlay rather than adding a hover trigger to fluxen's anchored frame (that frame's existing `open` is click/toggle/slot-based). If a general hover popup becomes useful beyond this strip, it can be promoted to fluxen later.

5. **Colours are deterministic from the item key.** A shared `id_color(key)` helper hashes the stable key with the same fixed-seed 64-bit FNV-1a and OKLCH convention as FoF's category palette (Morandi scale: about `L=0.68`, `C=0.06`; hue derived from the hash). It returns a CSS colour token; the same key has the same colour in the strip, the hover panel, and the kanban/page detail. The colour does not depend on which other items are present.

6. **An indicator uses only the icon's own effect.** The strip adds no animation of its own. `active=true` is semantic state: a preset glyph keeps its built-in motion while active and pauses it while idle; a text glyph stays static. The colour identity is unchanged.

7. **Summary is pushed; details are not fetched on hover.** `ActivityItem.detail` is built from the current feed snapshot already known by the layout, so hovering shows immediately with no round trip. Large or expensive detail (full job prompt/log/result, executor output) is not placed in every feed update: the panel shows the current summary, and full content lives on `/jobs` or `/executor`, or is fetched lazily only behind a revisioned key with a cache. Reconnect/rollback re-reads the current feed snapshot and the durable stores; it never replays or repairs missing historical activity frames.

8. **Jobs and executor are independent publishers with dedicated pages.** `jobs` publishes one item per non-terminal job (`job:<id>`) and removes it when terminal; `executor` publishes one item per connected executor (`executor:<device_id>`), breathing while a command is executing. Both register a dedicated page through `api.page`: `/jobs` is the kanban board and `/executor` lists connections and runs. The same detail builder is reused by the hover panel and the page/board, so the information is consistent. The strip stores no history; the pages read the extensions' stores.

## Rationale

A feed of small activity records lets any extension report background state without teaching the layout its domain. `tiles` matches the dynamic keyed nature of the strip and gives a row template and list slot for free. Fixed cell sizes and a layout-owned outer panel enforce the width budget while keeping dynamic detail visible. Hash-based colours give stable visual identity across views without allocating a palette per page. Keeping summary in the feed and full data in the stores avoids hover-time requests, cross-client open-state tracking and lost state on reconnect.

## Why not

- **Let extensions write arbitrary nodes into the centre zone**: width, hover and update behaviour would be duplicated and inconsistent; one wide node would push the nav links apart. The feed normalizes indicators and keeps details in a layout-owned panel.
- **Render activity with arbitrary frame children or a hand-built group**: a dynamic list needs row keys and append/remove/patch; `tiles` is the renderer's list container for exactly that shape.
- **Put a clipped panel inside a clipped `tiles` container**: `overflow` clipping cuts the popup; the panel must be a separate layer.
- **Lazy-load the whole hover detail**: hover latency, lost state on leave/re-enter and no reliable reconnection story; summary-first plus optional revisioned detail fetch is the boundary.
- **Persist the activity feed**: it is a current-state projection; persisting it duplicates job/executor history and adds stale-state cleanup. The stores remain authoritative on the dedicated pages.
- **Use a random colour or a global hue palette allocated by item order**: colours would change when other jobs appear; stable hashing keeps an item's identity across panels and pages.
- **Use a full-width status text ticker**: it violates the compact centre-zone budget and competes with navigation; long content belongs in the panel or page.

## Consequences and mitigations

- On startup or reconnect the layout reads the current feed snapshot; extensions rebuild active items from their stores/connections on startup. Completed history is visible on `/jobs` and `/executor`, not in the strip.
- If a feed item's `detail` builder reads large data, the extension should keep that builder cheap; expensive detail must go to the page or a revisioned lazy path.
- The hover overlay is layout-owned and can be changed once without touching publishers; only the `ActivityItem.detail` builder contract changes if detail becomes asynchronous.
- Hidden panels stay mounted so updates land; clients that reconnect get a fresh snapshot and an empty hover state, which is acceptable because hover is not durable UI state.
- The feed is per-app and owner-filtered; a missing or changed owner must remove or hide the item at the next update rather than leak it to another user.
