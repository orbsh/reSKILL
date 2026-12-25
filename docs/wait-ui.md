# Waiting for the user: `wait_ui` and `send_ui`

English | [简体中文](wait-ui.zh-CN.md)

This note records how a Python skill's forms and views meet a chat turn: where the waiting happens, what the timeout does, and why `send_ui` is a single delivery rather than a resumable loop. The authoring API lives in [`python-skills.md`](python-skills.md); the engine notes here explain the mechanics behind it.

## The author's two shapes

- `wait_ui` is synchronous control flow: send a form, receive the submitted values, then validate, retry or call the next service on the following lines. It costs the current turn waiting for the user, with a 300-second default deadline.
- `send_ui` is fire-and-forget: it draws a view and returns, the skill keeps running and finishes its tool call. A view that needs to react to a click uses an `@island` component whose `sink` callback runs later as direct business logic; a subprocess skill's declarative `form` view re-runs the skill on submit. Neither callback path returns to the LLM.
- Choose `wait_ui` when the same skill call needs the user's values to continue, and `send_ui` plus callbacks when the interaction should outlive the turn or the turn must not wait. Only `wait_ui` resumes the suspended skill call and carries its result into the same LLM turn.

## One turn, one thread, one process

Python skills run in the reSKILL host process. The chat engine drives its synchronous tool loop in a per-turn worker thread: `LLMAgent._drive_async` starts a `threading.Thread` around `_run_loop_sync`, and `_tool_run_script` calls `execute_sync`, so the skill method runs on that thread. `wait_ui` does not start a process or another thread; it parks the turn's own thread on `concurrent.futures.Future.result(timeout)`.

The reflux event loop stays free, and other turns have their own threads, so one waiting form does not block other users' turns or connections. It still consumes resources while it waits: the turn thread is parked, and `_drive_async` waits for the next event through `loop.run_in_executor(None, q.get)`, which holds one default-executor worker while the turn is idle. Many concurrent waiting forms can exhaust the default executor and delay other turns' skill and event work. The default timeout bounds how long one wait can occupy those threads.

The loop-thread guard is deliberate: `wait_ui` raises `RuntimeError` when `asyncio.get_running_loop()` succeeds, because blocking an event loop would stop every other request on it. A method that needs a form is therefore written as a synchronous `def`; an `async def` method is for non-blocking I/O and cannot call `wait_ui`.

## The wait contract

`self.ctx.wait_ui(view=None, *, fields=None, title="", submit="提交", timeout=None, key=None, props=None)` has a `ChatSkillRuntime` default timeout of 300 seconds. `timeout=None` means "use the runtime default", not "wait forever"; `timeout=` overrides it per call. There is no infinite-wait sentinel in the current API. A wait that never returns would keep the turn, its worker thread and the event-queue reader parked indefinitely.

The form node is appended to the turn's `views` slot before the thread parks. When the deadline passes, `wait_ui` raises `UISubmitTimeoutError` with an LLM-facing message such as `用户没有操作，填写收件信息超时（300 秒），本次技能执行已中断`. The timeout does not remove or withdraw the form node: there is no removal step in the runtime. The form is live-only — `wait_ui` appends it directly to the turn slot and never records it in the message's `views` envelope, so history replay or a reload does not recreate it.

A submit that arrives after the timeout does not resume the interrupted skill. The synchronous `Future` remains pending after `Future.result(timeout)` raises, so the sink can still complete it and the form's own callback can change its note to `已提交` if the node is still drawn, but no skill execution consumes that value. Treat a timed-out form as closed.

## `send_ui` and later clicks

`self.ctx.send_ui(...)` is the non-blocking output call: it appends views immediately and returns. The skill method continues, its return value still goes back to the LLM as the tool result, and the current turn continues to the next model call. A UI-only method may return `None` or empty data; the provider turns that into empty tool content, and the tool loop still runs the next model call rather than ending at the UI. There is no wait deadline on `send_ui` because nothing is waiting.

A click on an `@island` form or button runs later on the reflux connection, outside the original tool call. Its sink is wrapped by the `@island` decorator to rebuild a connection-level `SkillExecution` from `scope.ctx` and the `context.metadata` hooks. The callback can read `ctx.user` / `ctx.access_token` and perform ordinary business logic or update island signals, but it has no chat-turn `ChatSkillRuntime`: `ctx.available` is false, and `send_ui` / `wait_ui` raise. Its result is not sent back to the LLM and it does not automatically start a new LLM turn; the click itself has no built-in timeout.

### Which views survive to wait for a click

- A `wait_ui` form is live-only: it is appended to the turn's views slot and never recorded in the message envelope. It has the runtime's default 300-second deadline and disappears on reload or when the live row is replaced.
- A named `@island` view sent with `send_ui` is recorded by default (`record=True`): the message's `views` envelope stores `{"kind": "island", "name", "key", "props"}`. After the turn ends or the page reloads, history redraws the component from the running app with that key and props, and names its closure sinks as `layout.*` landings. Its click callback can therefore arrive arbitrarily later, with no 300-second or other built-in deadline, as long as the reSKILL process serves and the view can be redrawn.
- A raw node or a named view sent with `record=False` is live-only: when the turn ends, `chat._refresh_messages` replaces the live row and the view is gone. It cannot wait for a click after the turn. A form that must keep its inputs across a redraw should use a recorded `@island` whose state is reconstructible from props; otherwise `record=False` is the right live-only form.
- A subprocess skill's declarative `{"view": {"kind": "form", ...}}` is appended live-only by `view_adapter.py`; submitting it re-executes the skill with the declared `argv` and submitted values and draws the outcome in the form's note, not as a new LLM turn. It is not a post-turn callback either.
- History replay does not freeze a recorded island or mark a form submitted: a recorded form is redrawn active with its stored initial props, so it can be submitted again after a reload. One-shot action forms must therefore stay live-only (`wait_ui` or `send_ui(..., record=False)`); history should keep the outcome as text or a read-only card. `record=True` is for interactive cards and buttons whose click is meaningful again after replay.
- Callback registration is in the running process, not a durable job queue: a history redraw rebuilds the component callback from its name, key and props, but arbitrary closure state from the original turn is not restored after a reload or process restart. Keep durable state in props or an external store; then a recorded view can wait indefinitely, while a process restart or a gone connection means there is no click to receive.

The clearing moments are concrete: every page draw (`App._draw`) clears the non-`layout.*` entries of the connection's `device.landings` table and registers the page's own closures; `layout.*` entries are saved and restored around that clear, which is why shell and history-redrawn island callbacks (`ctx.island(..., path="layout")`) survive page turns. The hybrid navigation fast path does the same and keeps only `layout.*`. A disconnect or `app.evict` removes the whole `Device`, and its landing table with it; a reconnect starts with an empty table and history redraws recorded islands into `layout.*` again. A process restart loses all in-memory landings and closures. Turn end alone does not call `landings.clear()`: it removes a live-only view from the DOM and registers recorded history views as `layout.*`; a dangling live landing may remain in the dict until the next page draw, but there is no button left to click.

Only `wait_ui` resumes the suspended skill call and carries its result back into the same LLM turn. `send_ui` plus a later click is a single delivery followed by a direct business-logic callback; it is not a suspended continuation.

## No async twin

There is no async wait method on `ChatSkillRuntime` or `SkillCtx`. The current chat engine already runs the tool loop on the per-turn worker thread, so an async wait would park the same thread inside an event loop and only add a loop, futures settling across threads and a second API path. If the engine ever moves the tool loop onto a shared event loop where blocking would stop other turns, that architectural change is the point to introduce an async form API; do not add one as a convenience before then.
