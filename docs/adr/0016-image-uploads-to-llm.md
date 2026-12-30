# ADR 0016: Image uploads for the LLM are an extension handing out object links

English | [简体中文](0016-image-uploads-to-llm.zh-CN.md)

- Status: Accepted (2026-12-30); landed 2026-12-30
- Scope: the built-in `image_upload` extension, the composer `composer_prefix` / `composer_prompt` chat contribution seams, composer CSS and tests

## Context

The plan item asks for image uploads to the LLM to become an extension: the model receives an S3 link and downloads the image itself instead of the backend fetching the image first and passing it along. Before this change the composer had no extension surface inside its field box (only `api.chat_composer`, whose nodes sit in the input template above the field box), no way for an extension to add text to the outgoing user prompt from its own controls, and no built-in upload path to object storage.

The fluxen renderer already owns the file control and the async upload protocol: an `upload` field (`h.upload(tag=..., accept=..., multiple=...)`) renders the file picker, file chips, progress and cancel; its bytes go through the page runtime's `BOOT.hooks.upload` to reflux's `reflux.upload` seam or the direct-upload `reflux.upload_sign` seam (reflux ADR 0011 / 0014). Two platform facts constrain the design: `input.children` is a layout template, not loom field scope — a tagged field inside it is not packed into the enclosing composer loom, and anything interactive inside it belongs in its own nested loom with its own `sink` (fluxen input-template contract); and the HTTP upload request is a separate request from the WebSocket connection, so its `request.user` only resolves from an `X-Reflux-Token` header (cookie/SSO and dev-mode connections arrive anonymous).

## Decision

1. **Two chat contribution seams on the composer.** `api.chat_composer_prefix(fn)` (`fn(ctx, chat) -> nodes`) places nodes inside the composer's field box, left of the editable hole (the box's internal prefix); `chat.py` wraps the prefix nodes and the hole in an `rx-composer-content` frame inside `.rx-composer-field`, and keeps the old direct-hole shape when no prefix contribution exists. `api.chat_composer_prompt(fn)` (`fn(ctx, chat, data) -> str | None`) contributes extra user prompt text from the composer's submitted frame: `_prompt_text` appends each non-empty fragment after the typed text with a blank line, and both `on_send` and `on_embedded_send` use it. A raising contribution is logged (`chat.contribution.failed`) and skipped.

2. **`image_upload` is a built-in extension.** The composer prefix contributes a fluxen `upload` field (`tag="image"`, `accept="image/*"`, `multiple=True`, children = the `image` SVG icon, classes `rx-composer-upload`) inside a nested change loom (`submit=["change"]`, `sink=ctx.slot("image_upload.attach")`, `id="image-upload-<session digest>"`). The nested loom owns its own field and submits on upload completion/removal because the enclosing composer loom does not see fields inside the input template.

3. **Upload goes through reflux's server-side seam to an S3-compatible bucket.** The extension registers `reflux.upload` exclusively (framework mounts `/_reflux/upload`; boot advertises it; the page installs the upload adapter). The handler validates the image content type and `max_bytes`, generates the object key (`<prefix><uuid4hex>-<safe name>`), puts the bytes with boto3's default credential chain, and returns `{"url", "key"}`. The link is `public_base_url/<key>` when configured, otherwise a presigned GET URL valid for `link_expires`. Credentials never live in extension config; `boto3` is the `s3` optional extra.

4. **Attachment state is connection memory keyed by conversation.** The change-loom uplink stores the uploaded record (or clears it on remove) in `ctx.data["image_attachments"][<session digest>]`. The prefix contribution prefills the upload field from the stored record so a redraw shows the attachment again; the composer's own `reset="clear"` reaches the nested loom and clears both the field and its display after a send. `require_user` defaults to false because the HTTP upload request sees no user for cookie (SSO) and dev-mode connections; it is enabled only for token-form logins.

5. **The prompt carries Markdown image links.** The `composer_prompt` contribution pops the conversation's record and returns one `![name](url)` line per image. The sent/stored user message text therefore contains the object link (and the chat bubble renders it as an image), and the model downloads it itself.

6. **Styling stays product CSS.** `rx-composer-content` restates the nested textarea fill sizing the `.stack` trait gave the direct `.input-inner`; the upload widget is styled as a compact 28px icon button inside the box with inline file chips (name + remove) and compact progress/error rows. No fluxen change was needed.

## Why not

- **Pack the upload field into the composer loom directly.** Fluxen's documented contract says the field walk stops at `input` and `input.children` is layout, not field scope; changing that is an upstream semantic change for a case the nested-loom-with-own-sink pattern already covers.
- **Browser direct PUT via `reflux.upload_sign` + a signer extension.** It needs bucket CORS and a second signer config; handing the backend bytes through `reflux.upload` gives one extension, one config, and works with the existing page adapter. A deployment that wants direct uploads can enable reflux's `s3_upload` in its place, not both.
- **Insert the link into the composer textarea from the server.** Tagged fields do not follow slots and the server cannot write client field state; a prompt contribution is the one seam that owns "what the submitted fields contribute to the message".
- **Default `require_user = true`.** The upload HTTP request only resolves `X-Reflux-Token`; cookie/SSO and dev-mode deployments would always fail uploads with 401.
- **Persist attachments per message or session.** The attachment exists only until the message is sent; connection memory keyed by conversation is enough, and the uploaded object's record already lives in the message text once sent.

## Consequences and mitigations

- `composer` layout changes only when a `composer_prefix` contribution exists; existing pages/tests keep the direct-hole shape. Operator deployments enable `image_upload` in `[extensions] enabled`, configure `[extension.image_upload]` (`bucket` required; `prefix`, `region`, `endpoint_url`, `path_style`, `public_base_url`, `link_expires`, `max_bytes`, `require_user`), and install the `s3` extra.
- Tests: `tests/test_image_upload.py` (16 cases: upload seam, refusals, presigned fallback, anonymous default, prefix node shape and prefill, prompt joining/clearing/multiple images/session keying, composer hook placement and legacy shape, full `on_send` prompt assembly); `tools/gate_image_upload.py` 10/10 in Chromium (button inside the field box left of the textarea, file pick → bytes to the S3 fake, chip inside box, sent message renders the image link, send clears the chip, removed image drops the link, stored user text carries the Markdown link, console clean).
- Docs: DESIGN, README, llms and PLAN twins updated; no fluxen or reflux change.
