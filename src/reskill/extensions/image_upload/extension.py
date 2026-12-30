"""Image uploads to the LLM: the composer uploads the file, the message carries its S3 link.

The composer gains an image button inside its field box (the box's internal prefix) through the
`composer_prefix` chat contribution. The button is a fluxen `upload` field inside a nested change
loom that posts the bytes to this extension's `reflux.upload` seam; the handler validates the
request, stores the object in an S3-compatible bucket (boto3's default credential chain) and
returns a link. The uploaded record is kept in connection state keyed by the conversation, and a
redraw prefills the field with it. A `composer_prompt` contribution appends each attached image
as a markdown link to the user's message, which is what the model receives: the LLM downloads the
image itself instead of the backend fetching it and passing it along.
"""

from __future__ import annotations

import asyncio
import hashlib
import uuid
from typing import Any

from pydantic import BaseModel, ConfigDict, Field
from reflux.sdk import h

from reskill.icons import icon

__all__ = ["ATTACH_PREFIX", "ImageUploadConfig", "UPLINK", "make_client", "register"]

ATTACH_PREFIX = "image-upload-"
UPLINK = "image_upload.attach"
STATE_KEY = "image_attachments"


class ImageUploadConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    bucket: str = Field(min_length=1)
    prefix: str = ""
    region: str | None = None
    endpoint_url: str | None = None
    path_style: bool = False
    # A permanent public link (a CDN or bucket domain in front of the object). Without it the
    # link is a presigned GET URL that expires after `link_expires` seconds.
    public_base_url: str | None = None
    link_expires: int = Field(default=604800, gt=0, le=604800)
    max_bytes: int = Field(default=10 * 1024 * 1024, gt=0)
    # The framework's HTTP upload request only resolves the user from an `X-Reflux-Token` header,
    # so cookie (SSO) and dev-mode connections arrive anonymous. True is for token-form logins.
    require_user: bool = False


def _session_key(session_id: str) -> str:
    """The connection-state key for one conversation; also the upload loom's node id suffix."""
    return hashlib.sha1(session_id.encode("utf-8")).hexdigest()[:8]


def _normalize(prefix: str) -> str:
    cleaned = prefix.strip("/")
    return f"{cleaned}/" if cleaned else ""


def _safe_name(name: str) -> str:
    """The browser-reported filename reduced to one safe key segment (never a path)."""
    base = name.replace("\\", "/").rsplit("/", 1)[-1]
    cleaned = "".join(ch if (ch.isalnum() or ch in "._-") else "_" for ch in base)
    cleaned = cleaned.strip("._") or "image"
    return cleaned[:120]


def make_client(config: ImageUploadConfig) -> Any:
    try:
        import boto3
    except ImportError as error:
        raise RuntimeError(
            "the image_upload extension needs boto3 — `pip install reskill[s3]`"
        ) from error
    kwargs: dict[str, Any] = {}
    if config.region:
        kwargs["region_name"] = config.region
    if config.endpoint_url:
        kwargs["endpoint_url"] = config.endpoint_url
    if config.path_style:
        from botocore.config import Config as BotoConfig

        kwargs["config"] = BotoConfig(s3={"addressing_style": "path"})
    return boto3.client("s3", **kwargs)

def _link(config: ImageUploadConfig, client: Any, key: str) -> str:
    if config.public_base_url:
        return f"{config.public_base_url.rstrip('/')}/{key}"
    return client.generate_presigned_url(
        "get_object",
        Params={"Bucket": config.bucket, "Key": key},
        ExpiresIn=config.link_expires,
    )


def register(api) -> None:
    config = api.config(ImageUploadConfig)
    client = make_client(config)
    prefix = _normalize(config.prefix)

    def state_of(ctx: Any) -> dict[str, Any]:
        held = ctx.data.get(STATE_KEY)
        if not isinstance(held, dict):
            held = {}
            ctx.data[STATE_KEY] = held
        return held

    async def upload(request: Any, file: Any) -> Any:
        if config.require_user and request.user is None:
            return 401, "sign-in required"
        content_type = file.content_type or ""
        if not content_type.startswith("image/"):
            return 400, "only image uploads are accepted"
        if file.size > config.max_bytes:
            return 413, f"image too large: {file.size} > {config.max_bytes} bytes"
        key = f"{prefix}{uuid.uuid4().hex}-{_safe_name(file.name)}"
        await asyncio.to_thread(
            client.put_object,
            Bucket=config.bucket,
            Key=key,
            Body=file.body,
            ContentType=content_type,
        )
        url = await asyncio.to_thread(_link, config, client, key)
        api.log("image_upload.uploaded", key=key, size=file.size, content_type=content_type)
        return {"url": url, "key": key}

    api.hook("reflux.upload", upload, exclusive=True)

    def attach(ctx: Any, frame: dict) -> None:
        """The composer's change-loom submission: keep or clear this conversation's image."""
        if not isinstance(frame, dict):
            return
        marker = frame.get("id")
        if not isinstance(marker, str) or not marker.startswith(ATTACH_PREFIX):
            return
        data = frame.get("data")
        record = data.get("image") if isinstance(data, dict) else None
        session = marker[len(ATTACH_PREFIX) :]
        state = state_of(ctx)
        if record:
            state[session] = record
        else:
            state.pop(session, None)

    api.uplink(UPLINK, auth=True)(attach)

    def prefix_nodes(ctx: Any, chat: Any) -> list[Any]:
        session = _session_key(chat.session_id)
        stored = state_of(ctx).get(session)
        return [
            h.loom(
                h.upload(
                    tag="image",
                    accept="image/*",
                    multiple=True,
                    classes=["rx-composer-upload"],
                    children=[icon("image")],
                    source={"default": stored} if stored else None,
                ),
                sink=ctx.slot(UPLINK),
                submit=["change"],
                id=f"{ATTACH_PREFIX}{session}",
                classes=["nogrow", "rx-composer-upload-loom"],
            )
        ]

    def prompt(ctx: Any, chat: Any, data: Any) -> str | None:
        session = _session_key(chat.session_id)
        state = ctx.data.get(STATE_KEY)
        if not isinstance(state, dict):
            return None
        record = state.pop(session, None)
        items = record if isinstance(record, list) else [record] if isinstance(record, dict) else []
        links: list[str] = []
        for item in items:
            if not isinstance(item, dict):
                continue
            value = item.get("value")
            url = value.get("url") if isinstance(value, dict) else None
            if not isinstance(url, str) or not url:
                continue
            name = str(item.get("name") or "image")
            links.append(f"![{name}]({url})")
        return "\n".join(links) if links else None

    api.chat_composer_prefix(prefix_nodes)
    api.chat_composer_prompt(prompt)
