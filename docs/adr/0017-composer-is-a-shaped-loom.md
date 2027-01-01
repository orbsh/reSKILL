# ADR 0017: The chat composer is a shaped loom

English | [简体中文](0017-composer-is-a-shaped-loom.zh-CN.md)

- Status: Accepted (2027-01-01); landed 2027-01-01
- Scope: `reskill/chat.py::_composer_form`, `reskill.css` composer rules, composer contribution placement, `tests/test_chat.py`, `tests/test_upload.py`, browser gates, docs
- Supersedes the composer-layout clauses of ADR 0016 §1/§2/§7 and replaces the input-template shell in the `chat_composer_prefix` contract

## Context

The chat composer was built as an outer `loom#send` wrapping one `input#composer` whose `children`
layout template held everything else: the candidate picker contributions, a `.stack.rx-composer-field`
frame (which painted the visible box and carried the status `head`), the `composer_prefix`
contributions (the upload button), the editable hole, and the send button. Product CSS hid the
input's outer `.input-box` border and painted `.rx-composer-field` instead.

Fluxen ADR 0115 made a `loom` the shaped container (`box`, uniform padding, stack layout) and said
an `input` should not own its border/stack separately ("the form of a loom"). The shaped loom landed
without migrating the composer; the only residual was fluxen ADR 0119 extending the `stack` trait to
a shaped loom box. The composer also has three constraints that are not ordinary form layout:

1. `api.chat_composer` contributions (the built-in `suggest` picker) must stay inside the input's
   `children` template so fluxen ADR 0107 autocomplete keeps its input association (Tab/Enter/click
   fill the textarea, focus stays in the field).
2. `api.chat_composer_prefix` contributions (the built-in `upload` field inside a nested change
   loom) sit inside the visible box left of the editable text.
3. The status marker (`#composer-status`) straddles the top-left edge of the visible box via a
   frame `head_pos: {h: left, v: top}`; a shaped loom has no `head` attribute.

## Decision

1. **The send loom is the visible box.** `chat._composer_form` now builds:

   ```
   frame#composer-row
     frame.rx-composer-shell  (head=#composer-status, head_pos top-left)
       loom#send  box=True, classes=["rx-composer-field"]
         frame.stack.rx-composer-layout
           frame.rx-composer-content
             *composer_prefix contributions
             input tag="text", id="composer", multiline=True,
             children=[*composer contributions] if any
           frame.stack-actions
             button("发送")
   ```

   The loom carries `submit: ["enter", "button"]`, `reset: "clear"` and `dest.value` to the send
   slot as before. Product CSS targets `#composer-row .loom.rx-composer-field` for the frosted
   surface, border, radius, padding and shadow; fluxen's generic `.loom.boxed` edge/padding is
   overridden there.

2. **The loom's direct `.stack` frame owns responsive layout.** Fluxen ADR 0119 makes the shaped
   loom a stack container (`:where(.input-box, .loom):has(> .stack)`), so the existing ADR 0101
   contract applies unchanged: `.stack` lays content and `.stack-actions` in one row at wide width,
   stacks them under the 24rem container query, and stacks on `textarea[data-multiline="true"]`.
   The input field is a plain direct field in the content row again; no input template carries the
   box layout or the send button.

3. **Composer contributions keep their seams, with the input template reduced to the candidate
   picker.** `api.chat_composer(fn)` nodes still render inside `input.children`; that is the only
   template role left, and it is why fluxen ADR 0107 autocomplete still works. When such extras
   exist the input renders a transparent `.input-box` around the picker and the textarea; the
   picker is `position: absolute` above the loom box (16px gap so it clears the status marker).
   Without extras the input is a bare textarea in the content row. `api.chat_composer_prefix(fn)`
   nodes move out of the input template into `.rx-composer-content` left of the input field; the
   function signature and the nested upload loom (own `submit: ["change"]`/uplink) are unchanged.
   `api.chat_composer_prompt(fn)` is unchanged.

4. **The status marker rides a transparent shell frame.** Because shaped looms have no `head`,
   `frame.rx-composer-shell` wraps only the loom with `head=frame(id="composer-status", ...)` and
   `head_pos: {h: left, v: top}`. The shell has no padding/gap, so its top edge equals the loom's
   top edge; the marker stays on the field box edge and the absolutely positioned suggestion rows
   sit clear of it. No fluxen wire/head change is needed.

5. **CSS ownership moves to the loom.** `#composer-row .loom.rx-composer-field` paints the box;
   `.rx-composer-content` and its inner `.input-box` are transparent flex rows; `.rx-suggest-picker`
   is absolute above the box; `.rx-composer-shell` is pointer-transparent and the field box keeps
   `pointer-events: auto`; the existing `#messages` bottom padding and floating-overlay geometry are
   unchanged. `.rx-composer-layout`, `.rx-composer-content` and the inner `.input-box` are
   `position: static` so the picker's containing block is the loom. When the stack switches to a
   column (under 24rem or `data-multiline="true"`), the content row also switches to a column and
   prefix/upload contributions move above the input field (`order: -1`). The composer textarea
   (including a bare textarea without `input.children`) carries the same reset (no border/padding,
   `field-sizing: content`, inherited `--line-height`) so multiline detection works and the visible
   box stays the loom. The radius follows `--input-round` once fluxen's unlayered `component.css`
   tail is wrapped back in `@layer components` (fluxen ADR 0119).

## Why not

- **Keep the input-template shell and only restyle the loom.** The window box would still be a
  frame/input template, leaving ADR 0115's "input does not own border/stack" undone and keeping the
  composer a counterexample to the shaped-loom model.
- **Move the suggestion picker out of `input.children`.** It would lose ADR 0107's candidate-list
  association (Tab/Enter/click filling the textarea with focus kept); restoring that needs a new
  fluxen association/protocol feature for one page.
- **Add `head`/`head_pos` to `LoomAttr` for the status marker.** A wire/schema/protocol change just
  to carry a marker; the existing frame wrapper gives identical geometry with no protocol change.
- **Put prefix nodes as loom siblings without a content frame.** The stack trait groups direct
  content children and `.stack-actions`; a content row is what keeps the upload button left of the
  textarea on one line and stacked above the action group at narrow widths.

## Consequences

- Composer visual geometry is preserved: the visible box is still `.rx-composer-field`, the status
  marker sits on its top edge, candidate rows stay above it, upload stays inside the box left of the
  textarea, and the send button stays in `.stack-actions`.
- The `composer_prefix` contract description changes from "inside the input template hole" to
  "inside the shaped loom's content row left of the input field"; the API is the same. ADR 0016's
  composer-layout clauses are updated to point here.
- Fluxen gains no wire change; ADR 0119 only extends the existing stack trait to `.loom` boxes.
- Tests: `tests/test_chat.py` asserts the shell head, the loom `box` and the stack layout;
  `tests/test_upload.py` asserts prefix nodes in `.rx-composer-content` and a prefix-free content
  row; gates `gate_extensions.py` (suggestions, geometry, status marker, floating composer),
  `gate_upload.py` (upload inside the box, send reset), and the other chat gates stay green.
