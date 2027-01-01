"""Settings page: write core.css's token surface into the page-options slot.

Page options are a fluxen mechanism, not an invention of this page. `#main` has no
`data-config`, so the slot attached above it uses the default name `__CONFIG__` (fluxen ADR
0038 §2). The slot holds one object; its members decide the page options one by one — the page's
own half first, the producer side last. The renderer mirrors scalar members onto the document root
as `data-<member>`, and the browser-side table (`www/static/reflux.js`'s `TOKENS`) maps them to
`:root` custom properties. This page therefore introduces no new frame and no new action:

1. **Write**: one group's outlet is `dest={"value": {"name": "__CONFIG__", "scope": "both", "merge": True}}`; `both` means
   "change locally first and send upstream at the same time" (fluxen ADR 0031 §1). A group has only
   one outlet, so this requirement has no other legal shape.
2. **Remember**: `extension.py` claims the uplink for `on_config`, which validates against the
   whitelist, checks value ranges, merges, and then writes to disk on a throttle.
3. **Initial value**: the first time a device is drawn, `seed` sets the stored object into this
   slot, so a new connection, a refresh, or a device switch starts with the user's choices.

**The export is a table, not a field at a time**: `TOKENS` says which independently settable tokens
exist on core's `:root` and what kind each one is. The page generates controls from it, validation
chooses by kind, and the browser-side table looks up by kind too. There is thus one source of truth
in three places: the name (the variable name on `:root` after removing `--`) and its kind. Adding a
token is one row in the table, not three edits.

**The table is the base section of `@layer semantic`**: core places leaves that the host can replace
wholesale there, in four blocks, thirty-one in all — theme (thirteen colour roles and their `--on-*`
foregrounds: `primary`/`on-primary`, `secondary`/`on-secondary`, `accent`/`on-accent`,
`disabled`/`on-disabled`, `warn`/`on-warn`, `error`/`on-error`, `border-color`), typography
(`fg`/`bg`, `font-size`/`font-family`, `line-height`, `indent`, `pad`), decoration (`round`/
`input-round`, `border-width`/`border-style`, `focus-width`, `shadow-opacity`, `blur`), and motion
(`motion-duration`/`motion-easing`, plus `frame-fade-duration`/`frame-fade-easing` for the frame
mount flash). Derived values (`surface`, `muted-fg`, `wash`, `ring`, `ink`,
`gloss`, `shadow-color`, `shadow-ink`, `pad-sm`/`pad-md`, size steps, `motion-fast`/`motion-slow`) are
not in the table; they are listed in `DERIVED`.

**Colors are `oklch` triples**: a member value stores `L C H` (three numbers), and `oklch(...)` is
composed exactly once, in `reflux.js`; "color space" is therefore one decision, not a string spread
across a dozen values. An empty value means "not set" and restores core's default (including the
paired `light-dark(a, b)`).
"""

from __future__ import annotations

import asyncio
import json
import re
from pathlib import Path
from typing import Any

from reflux import Context
from reflux.sdk import h
from reflux.sdk.types import Accrete

__all__ = [
    "CONFIG",
    "CORE",
    "DEFAULTS",
    "DERIVED",
    "GROUPS",
    "KEYWORDS",
    "LABELS",
    "MEMBERS",
    "PAPERS",
    "PAPER_LABELS",
    "Store",
    "TOKENS",
    "flatten",
    "merge",
    "on_config",
    "page",
    "seed",
    "state",
]

CONFIG = "__CONFIG__"  # fluxen's page-options slot; `#main` has no `data-config`, so this is the default name

# core.css's `@layer semantic` base section is the authoritative list: **thirty-one** leaves the host can
# replace wholesale, in four blocks — theme (13 colour roles / on-colours), typography (`fg`/`bg`, type
# metrics, whitespace), decoration (radii, border, focus, shadow opacity, blur), motion (duration, easing,
# frame mount fade duration and easing).
# The order is the control order on the page. Computed values live in the derived section and are listed in `DERIVED`.
TOKENS: dict[str, str] = {
    "primary": "color",
    "on-primary": "color",
    "secondary": "color",
    "on-secondary": "color",
    "accent": "color",
    "on-accent": "color",
    "disabled": "color",
    "on-disabled": "color",
    "warn": "color",
    "on-warn": "color",
    "error": "color",
    "on-error": "color",
    "border-color": "color",
    "canvas": "color",
    "fg": "color",
    "bg": "color",
    "font-size": "length",
    "font-family": "font",
    "line-height": "number",
    "indent": "length",
    "pad": "length",
    "round": "length",
    "input-round": "length",
    "border-width": "length",
    "border-style": "keyword",
    "focus-width": "length",
    "shadow-opacity": "ratio",
    "blur": "length",
    "motion-duration": "duration",
    "motion-easing": "easing",
    "frame-fade-duration": "duration",
    "frame-fade-easing": "easing",
}

DERIVED: dict[str, str] = {
    "surface": "从 bg 变淡的层（提明度、降彩度）",
    "muted-fg": "fg 与 bg 的 55% 混合：弱化文字",
    "wash": "fg 的 12% 覆盖：指针停留的底色",
    "ring": "fg 的 18% 覆盖：焦点环的颜色",
    "ink": "阴影的绝对黑",
    "gloss": "玻璃的绝对白",
    "shadow-color": "var(--ink)",
    "shadow-ink": "shadow-color 按 --shadow-opacity 的透明覆盖",
    "fade-in-out-color": "bg 派生的挂载区域闪动色（可覆盖）",
    "pad-sm": "pad 的 20% 留白台阶",
    "pad-md": "pad 的 60% 留白台阶",
    "size-sm": "类型刻度的固定台阶：设置项只给一个字号，整条 scale 不逐项开放",
    "size-md": "类型刻度的固定台阶：设置项只给一个字号，整条 scale 不逐项开放",
    "size-lg": "类型刻度的固定台阶：设置项只给一个字号，整条 scale 不逐项开放",
    "size-xl": "类型刻度的固定台阶：设置项只给一个字号，整条 scale 不逐项开放",
    "size-xxl": "类型刻度的固定台阶：设置项只给一个字号，整条 scale 不逐项开放",
    "motion-fast": "motion-duration 的一半：快档动效",
    "motion-slow": "motion-duration 的两倍：慢档动效",
}

THEME = [
    "primary", "on-primary", "secondary", "on-secondary", "accent", "on-accent",
    "disabled", "on-disabled", "warn", "on-warn", "error", "on-error", "border-color", "canvas",
]
TYPOGRAPHY = ["fg", "bg", "font-size", "font-family", "line-height", "indent", "pad"]
DECORATION = ["round", "input-round", "border-width", "border-style", "focus-width", "shadow-opacity", "blur"]
MOTION = ["motion-duration", "motion-easing", "frame-fade-duration", "frame-fade-easing"]
GROUPS: list[tuple[str, str, list[str]]] = [
    ("theme", "主题 · 配色（十四个角色）", THEME),
    ("typography", "排版 · 文字与留白", TYPOGRAPHY),
    ("decoration", "装饰 · 边框、阴影与模糊", DECORATION),
    ("motion", "动效 · 时长、缓动与 frame 挂载闪烁", MOTION),
]

LABELS: dict[str, str] = {
    "primary": "主色",
    "on-primary": "主色上的字",
    "secondary": "次色",
    "on-secondary": "次色上的字",
    "accent": "强调色",
    "on-accent": "强调色上的字",
    "disabled": "禁用",
    "on-disabled": "禁用上的字",
    "warn": "警告",
    "on-warn": "警告上的字",
    "error": "错误",
    "on-error": "错误上的字",
    "border-color": "边框",
    "canvas": "外层画布",
    "fg": "文字颜色",
    "bg": "背景颜色",
    "font-size": "字号",
    "font-family": "字体栈",
    "line-height": "行距",
    "indent": "缩进",
    "pad": "留白",
    "round": "圆角",
    "input-round": "输入框圆角",
    "border-width": "边框宽",
    "border-style": "边框线型",
    "focus-width": "焦点环宽",
    "shadow-opacity": "阴影浓度",
    "blur": "模糊",
    "motion-duration": "动效时长（毫秒）",
    "motion-easing": "缓动曲线",
    "frame-fade-duration": "frame 挂载闪烁时长（毫秒）",
    "frame-fade-easing": "frame 挂载闪烁缓动",
}

CORE: dict[str, str] = {
    "primary": "0.7 0.12 182.49",
    "on-primary": "0.18 0 0",
    "secondary": "0.93 0 0",
    "on-secondary": "0.18 0 0",
    "accent": "0.98 0.06 107.14",
    "on-accent": "0.18 0 0",
    "disabled": "0.6 0 0",
    "on-disabled": "0.98 0 0",
    "warn": "0.84 0.12 92.82",
    "on-warn": "0.18 0 0",
    "error": "0.63 0.19 23.03",
    "on-error": "0.98 0 0",
    "border-color": "0.93 0 0",
    "canvas": "0.93 0.03 112",
    "fg": "0.18 0 0",
    "bg": "0.975 0.016 92",
    "font-size": "20（1.25rem）",
    "font-family": "Helvetica Neue, Tahoma, Arial, PingFangSC-Regular, Hiragino Sans GB, Microsoft Yahei, sans-serif",
    "line-height": "1.5",
    "indent": "20（1rem）",
    "pad": "10（0.5rem）",
    "round": "10",
    "input-round": "0.35em（≈5.6px）",
    "border-width": "1",
    "border-style": "solid",
    "focus-width": "max(2px, 0.15em)",
    "shadow-opacity": "0.1",
    "blur": "10",
    "motion-duration": "180",
    "motion-easing": "ease",
    "frame-fade-duration": "600",
    "frame-fade-easing": "ease",
}

KEYWORDS = ("solid", "dashed", "dotted", "double", "none")

# The fifteen semantic color tokens share one **swatch**: the row shows a block of color and its `oklch()` literal;
# hovering expands three sliders (one each for L, C, H, each with a number field). The field packs the
# `L C H` triple, so member values, the validator, and the browser side do not need to know a control
# exists. Lightness is one of the three; this version has no per-token pinned constant.

WORDS_SLOT = "palettes.words"
PAPER_SLOT = "palettes.paper"

# The paper style for every layer above the coloured outer background. These are app-level
# choices, not core tokens: the value rides the page-options slot and the renderer mirrors it as
# `data-paper` on the mount root, where reskill.css selects the paper surface.
PAPERS = ("white", "cream")
PAPER_LABELS = {"white": "白色", "cream": "米白"}

DEFAULTS: dict[str, Any] = {"sketch": False, "paper": "cream"}  # tokens are not defaulted: unset means core's default


def _bool(value: Any) -> bool | None:
    if isinstance(value, bool):
        return value
    if isinstance(value, str) and value.lower() in ("true", "false"):
        return value.lower() == "true"
    return None


def _paper(value: Any) -> str | None:
    text = value.strip().lower() if isinstance(value, str) else ""
    return text if text in PAPERS else None


def _color(value: Any) -> str | None:
    """Normalize `L C H` into the same triple. Ranges: lightness 0–1, chroma 0–0.4, hue 0–360.

    Also accepts an already-written `oklch(L C H)`: this value is edited by a person, not only by a
    program.
    """
    text = value.strip() if isinstance(value, str) else ""
    if text.lower().startswith("oklch(") and text.endswith(")"):
        text = text[6:-1]
    parts = [part for part in re.split(r"[\s,]+", text.strip()) if part]
    if len(parts) != 3:
        return None
    try:
        light, chroma, hue = (float(part.rstrip("%")) for part in parts)
    except ValueError:
        return None
    if not (0.0 <= light <= 1.0 and 0.0 <= chroma <= 0.4 and 0.0 <= hue <= 360.0):
        return None
    return f"{light:g} {chroma:g} {hue:g}"


def _length(value: Any) -> str | None:
    """A number from 0–64 (the browser adds the pixel unit). A `px` suffix is accepted and removed."""
    if isinstance(value, bool):  # bool is an int subclass; do not let it through here
        return None
    text = value.strip() if isinstance(value, str) else value
    if isinstance(text, str) and text.lower().endswith("px"):
        text = text[:-2]
    try:
        number = float(text)
    except (TypeError, ValueError):
        return None
    if not 0.0 <= number <= 64.0:
        return None
    return f"{number:g}"


def _keyword(value: Any) -> str | None:
    text = value.strip().lower() if isinstance(value, str) else ""
    return text if text in KEYWORDS else None


def _font(value: Any) -> str | None:
    """A font stack: comma-separated names, possibly quoted.

    The value is written verbatim into `--font-family`, so it must be **one value**: empty, too long
    (>120), or containing `;`, braces, angle brackets, or newlines is rejected — those characters
    could make it look like a declaration rather than a font name.
    """
    text = value.strip() if isinstance(value, str) else ""
    if not text or len(text) > 120:
        return None
    if len(text.splitlines()) != 1 or any(ch in "{};<>" for ch in text):
        return None
    return re.sub(r"\s*,\s*", ", ", text)


def _number(value: Any) -> str | None:
    """A unitless number in a readable range (line-height: 0.5–3)."""
    if isinstance(value, bool):
        return None
    text = value.strip() if isinstance(value, str) else value
    try:
        number = float(text)
    except (TypeError, ValueError):
        return None
    if not 0.5 <= number <= 3.0:
        return None
    return f"{number:g}"


def _ratio(value: Any) -> str | None:
    """A unitless ratio in 0–1 (an opacity)."""
    if isinstance(value, bool):
        return None
    text = value.strip() if isinstance(value, str) else value
    try:
        number = float(text)
    except (TypeError, ValueError):
        return None
    if not 0.0 <= number <= 1.0:
        return None
    return f"{number:g}"


def _duration(value: Any) -> str | None:
    """A time in milliseconds (0–5000); the browser appends `ms`. An `ms` suffix is accepted and removed."""
    if isinstance(value, bool):
        return None
    text = value.strip() if isinstance(value, str) else value
    if isinstance(text, str) and text.lower().endswith("ms"):
        text = text[:-2]
    try:
        number = float(text)
    except (TypeError, ValueError):
        return None
    if not 0.0 <= number <= 5000.0:
        return None
    return f"{number:g}"


_EASING_WORDS = ("linear", "ease", "ease-in", "ease-out", "ease-in-out", "step-start", "step-end")
_CUBIC = re.compile(
    r"cubic-bezier\(\s*([+-]?\d*\.?\d+)\s*,\s*([+-]?\d*\.?\d+)\s*,"
    r"\s*([+-]?\d*\.?\d+)\s*,\s*([+-]?\d*\.?\d+)\s*\)"
)


def _easing(value: Any) -> str | None:
    """A CSS easing: a named curve, or cubic-bezier(x1, y1, x2, y2) with x values in range."""
    text = value.strip() if isinstance(value, str) else ""
    if not text or len(text) > 80 or any(ch in text for ch in "{};<>") or "\n" in text:
        return None
    lowered = text.lower()
    if lowered in _EASING_WORDS:
        return lowered
    match = _CUBIC.fullmatch(lowered)
    if not match:
        return None
    x1, y1, x2, y2 = (float(part) for part in match.groups())
    if not (0.0 <= x1 <= 1.0 and 0.0 <= x2 <= 1.0 and -10.0 <= y1 <= 10.0 and -10.0 <= y2 <= 10.0):
        return None
    return "cubic-bezier(" + ", ".join(f"{part:g}" for part in (x1, y1, x2, y2)) + ")"


_BY_KIND = {"color": _color, "length": _length, "number": _number, "ratio": _ratio, "keyword": _keyword, "font": _font, "duration": _duration, "easing": _easing}

MEMBERS: dict[str, Any] = {"sketch": _bool, "paper": _paper, **{name: _BY_KIND[kind] for name, kind in TOKENS.items()}}


def flatten(payload: Any) -> dict:
    """Flatten the object packed by a group into `{member: value}`: the payload is `{tag: value}`
    (ADR 0032 §2), and the value is the value, with no wrapper layer.

    Member values are scalars (string / number / boolean); `None` means "this member has no value"
    and an object is malformed — neither enters state. A payload that is not an object yields `{}`
    and never raises.
    """
    if not isinstance(payload, dict):
        return {}
    return {
        name: value
        for name, value in payload.items()
        if value is not None and not isinstance(value, dict)
    }


def merge(state: dict, patch: dict) -> tuple[dict, list[str]]:
    """The new state after whitelist and range validation, plus the members that were dropped.

    An empty value is not a bad value: **clearing a field means "unset"**, the member leaves state,
    and core's defaults (including the paired `light-dark`) return. Only "has a value but is invalid"
    goes into `rejected` — a group's outlet packs all its fields on every upstream send, so empty
    ones arrive every frame; they are not errors.

    Only members that **pass validation and actually differ** are replaced, so an upstream message
    that changes nothing does not touch the file.
    """
    merged = dict(state)
    rejected: list[str] = []
    for name, value in patch.items():
        check = MEMBERS.get(name)
        if check is None:
            rejected.append(name)
            continue
        if isinstance(value, str) and not value.strip():
            merged.pop(name, None)
            continue
        clean = check(value)
        if clean is None:
            rejected.append(name)
            continue
        merged[name] = clean
    return merged, rejected


class Store:
    """The one thing this application remembers: page options.

    Writes are **throttled**: `submit=["change"]` sends upstream on every keystroke (sliders and
    inputs alike), so rapid changes within a short interval write only the last one; an unchanged
    value is not written. Writes are atomic (write `.tmp`, then `replace`) because the next process
    reads the file back.
    """

    def __init__(self, path: str | Path = ".reskill-settings.json", delay: float = 0.35) -> None:
        self.path = Path(path)
        self.delay = delay
        self.state: dict[str, Any] = dict(DEFAULTS)
        self.writes = 0  # number of disk writes; tests and snapshots read it
        self.rejected: list[str] = []
        self._timer: asyncio.TimerHandle | None = None

    def load(self) -> dict:
        """Read back the stored file (missing file, bad JSON, and non-whitelisted members all mean "none")."""
        try:
            stored = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return self.state
        self.state, _ = merge(self.state, stored if isinstance(stored, dict) else {})
        return self.state

    def apply(self, payload: Any) -> dict:
        """One upstream message: merge, schedule a write if changed, and return the merged state."""
        before = dict(self.state)
        self.state, self.rejected = merge(self.state, flatten(payload))
        if self.state != before:
            self.save_soon()
        return self.state

    def save_soon(self) -> None:
        """Schedule a write with a `delay` throttle window; another change within the window postpones it."""
        if self._timer is not None:
            self._timer.cancel()
            self._timer = None
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:  # no loop (a test called the handler directly): write now, do not pretend it was scheduled
            self.flush()
            return
        self._timer = loop.call_later(self.delay, self.flush)

    def flush(self) -> None:
        """Write once, immediately. `self.writes` records the count so tests can distinguish scheduled from written."""
        self._timer = None
        temp = self.path.with_name(self.path.name + ".tmp")
        try:
            temp.write_text(json.dumps(self.state, ensure_ascii=False, indent=1), encoding="utf-8")
            temp.replace(self.path)
        except OSError as exc:  # there is no "disk full" setting: log it instead of turning a click into a crash
            print(f"[settings] could not write {self.path}: {exc!r}", flush=True)
            return
        self.writes += 1


settings = Store()


def state() -> Store:
    """This store: exactly one per application, because there is only one application."""
    return settings


def seed(ctx: Context) -> None:
    """Write the slot the first time each device is drawn (ADR 0001 §5).

    Order matters: a slot write is one `send`, and the page frame is emitted at the end of `_draw`,
    so values arrive before the structure; by the time the renderer receives the first page tree,
    the members are already present.
    """
    if ctx.data.get("config_seeded"):
        return
    ctx.data["config_seeded"] = True
    # The slot holds an **object**: fluxen reads this node's `source.default` (`config_members`), so pass
    # it through a structureless `frame` — the same shape used by the walkthrough page's `payload()`.
    ctx.slot(CONFIG).set(h.frame(slot={'value': {'default': dict(state().state)}}))


def field(name: str, kind: str, value: Any) -> Accrete:
    """One token per row: label, control, and (for colors) a live swatch.

    The swatch shows the color in effect right now through the `rx-swatch-<token>` class (the
    `rx-swatch` preset gives it its box), so it reads the variable without a second state copy.
    A field's `tag` is the member name; the group's outlet packs it.

    Colours are a swatch plus a copyable literal; hovering expands three sliders (L, C, H). The
    rest are number fields (sizes, line-height, indent, whitespace, radii, border/focus widths,
    shadow opacity, blur), a picked line style, or a text field for the font stack.
    """
    if kind == "color":
        # A colour is a `picker` kind, not a node type of its own (fluxen ADR 0052): the field picks three
        # numbers (L, C, H), which is the same shape as every other stated picker. The token's value is one
        # string, which is what the field packs and what the validator reads.
        control: Accrete = h.picker(
            tag=name,
            kind={"type": "color"},
            id=f"cfg-{name}",
            slot={
                'value': {'default': value},
                'placeholder': {'default': CORE.get(name, "")},
            },
        )
    elif kind == "keyword":
        # A `select`'s option rows come from its `options` slot (ADR 0050 §three). The value does not
        # come from here: `tag` gives it a member in the group, and the group packs and sends it.
        # Collapsed by default: the page shows only the current word; expanding reveals all five
        # (`expand`, ADR 0049).
        control = h.picker(
            tag=name,
            role="cfg",
            expand=True,
            id=f"cfg-{name}",
            slot={
                'value': {'default': value},
                'options': {'name': WORDS_SLOT},
                'placeholder': {'default': CORE.get(name, "")},
            },
        )
    elif kind in ("font", "easing"):
        # A font stack and an easing are each one value, not a vocabulary: a text field, validated once on
        # the server and once in the browser.
        control = h.input(
            tag=name,
            kind="text",
            role="cfg",
            id=f"cfg-{name}",
            slot={'value': {'default': value}, 'placeholder': CORE.get(name, "")},
        )
    else:
        control = h.input(
            tag=name,
            # Length is a number, not an interval (ADR 0050): an `input`'s kind only describes the form; bounds
            # belong to the slider component (`picker`). Empty is no longer 0 — it packs as `null`, which
            # the validator reads as "unset".
            kind="number",
            role="cfg",
            id=f"cfg-{name}",
            slot={'value': {'default': value}, 'placeholder': CORE.get(name, "")},
        )
    preview = (
        h.frame(
            # The dynamic token name is a class, not an inline style: `rx-swatch` is the box, and
            # `rx-swatch-<token>` binds the colour. Inline style is host-owned in reflux (ADR 0010).
            variant="swatch",
            classes=[f"rx-swatch-{name}"],
            id=f"here-{name}",
        )
        if kind == "color"
        else h.text("")
    )
    return h.frame(
        h.text(f"{LABELS.get(name, name)} · {name}", variant="muted"),
        control,
        preview,
        grid={"grid-template-columns": "1fr 3fr 26px", "gap": "8px", "align-items": "center"},
        id=f"setting-{name}",
    )


def page(ctx: Context, match) -> Accrete:
    """Settings page — one group, core's whole token surface generated as fields, one outlet.

    The outlet writes once (the group is unique), `submit=["change"]` means "send whenever a value
    changes", and `reset="keep"` means "do not clear after sending" — clearing is for forms, while
    settings are not one-shot submissions.
    """
    seed(ctx)
    now = state().state
    # The palette is one send, not part of the page tree: a `select`'s options can only be read from a
    # **slot** (`bind_list` only accepts slots), so write all three groups once per connection — a slot
    # lives longer than one `create`, so a second visit to this page need not rewrite it.
    if not ctx.data.get(f"{WORDS_SLOT}.seeded"):
        ctx.data[f"{WORDS_SLOT}.seeded"] = True
        words = ctx.slot(WORDS_SLOT)
        for word in KEYWORDS:
            words.append(h.text(word, id=word))
    if not ctx.data.get(f"{PAPER_SLOT}.seeded"):
        ctx.data[f"{PAPER_SLOT}.seeded"] = True
        papers = ctx.slot(PAPER_SLOT)
        for paper in PAPERS:
            papers.append(h.text(PAPER_LABELS[paper], id=paper))
    groups: list[Accrete] = []
    for key, title, names in GROUPS:
        groups.append(
            h.frame(
                h.text(title, variant="heading-3"),
                *[field(name, TOKENS[name], now.get(name, "")) for name in names],
                grid={"grid-template-rows": f"auto repeat({len(names)}, auto)", "gap": "8px"},
                variant="card",
                id=f"group-{key}",
            )
        )
    return h.frame(
        h.text("设置", variant="heading-1"),
        h.text(
            "core.css 的 semantic 层：主题／排版／装饰／动效四块设置（主题十四个颜色角色（含外层画布），排版文字与留白，装饰边框、阴影与模糊，动效时长与缓动、frame 挂载闪烁时长与缓动）；颜色每个都是一块方片加可复制的 `oklch()` 字面量——"
            "悬浮展开 L／C／H 三根滑块；其余填数字（字号、行距、缩进、留白、圆角、边框宽、焦点环宽、阴影浓度、模糊、动效时长、frame 挂载闪烁时长）、线型、缓动曲线或字体栈。"
            "存的是 oklch 三元组 `L C H`（亮度 0–1、彩度 0–0.4、色相 0–360）。值一变本机立刻生效，同时上行到服务端记住（ADR 0001）。"
            "背景颜色设置的是最外层画布；上层的卡片统一用纸色，纸色风格可选白色或米白。",
            variant="muted",
        ),
        h.loom(
            h.frame(
                h.frame(
                    h.text("线框模式（渲染器自己画的边框）", variant="muted"),
                    h.input(
                        tag="sketch",
                        kind="bool",
                        role="cfg",
                        id="cfg-sketch",
                        slot={'value': {'default': now["sketch"]}},
                    ),
                    grid={"grid-template-columns": "1fr 2fr", "gap": "8px", "align-items": "center"},
                    id="setting-sketch",
                ),
                h.frame(
                    h.text("纸色风格 · paper", variant="muted"),
                    h.picker(
                        tag="paper",
                        role="cfg",
                        expand=True,
                        id="cfg-paper",
                        slot={
                            'value': {'default': now.get("paper", "")},
                            'options': {'name': PAPER_SLOT},
                            'placeholder': {'default': DEFAULTS.get("paper", "")},
                        },
                    ),
                    h.frame(variant="swatch", classes=["rx-swatch-paper"], id="here-paper"),
                    grid={"grid-template-columns": "1fr 3fr 26px", "gap": "8px", "align-items": "center"},
                    id="setting-paper",
                ),
                *groups,
                grid={"grid-template-rows": f"auto repeat({len(groups)}, auto)", "gap": "14px"},
                id="config-rows",
            ),
            submit=["change"],
            reset="keep",
            id="config-form",
            dest={'value': {'name': CONFIG, 'scope': "both", 'merge': True}},
        ),
        h.text("白名单之外或值域之外的成员会被丢掉，两处都查：浏览器不是可信的一侧。", variant="muted"),
        h.text(id="settings-note", slot={'value': {'name': "settings.note"}}),
        id="settings-page",
        grid={
            "grid-template-rows": "auto auto auto auto auto",
            "gap": "12px",
            "align-content": "start",
            "height": "100%",
            "min-height": "0",
        },
        variant="scroll-page",
    )


async def on_config(ctx: Context, frame: dict) -> None:
    """One settings uplink: merge, validate, and write on a throttle. The status row says what was dropped."""
    store = state()
    before = dict(store.state)
    store.apply(frame.get("data"))
    lost = [name for name in store.rejected if name]
    if lost:
        ctx.slot("settings.note").set(h.text(f"没有接受：{', '.join(sorted(lost))}（白名单或值域）"))
    elif store.state != before:
        ctx.slot("settings.note").set(h.text(f"已保存：{', '.join(sorted(store.state))}"))
