"""File uploads to the LLM: the composer uploads the file, the message carries its S3 link.

The composer gains an attach button inside its field box (the box's internal prefix) through the
`composer_prefix` chat contribution. The button is a fluxen `upload` field inside a nested change
loom that posts the bytes to this extension's `reflux.upload` seam; the handler checks the
configured format list and size limit, stores the object in an S3-compatible bucket (boto3's
default credential chain) and returns a link. The uploaded record is kept in connection state
keyed by the conversation, and a redraw prefills the field with it. A `composer_prompt`
contribution appends each attached file to the user's message as a markdown image (images) or a
markdown link (everything else), which is what the model receives: the LLM downloads the file
itself instead of the backend fetching it and passing it along.
"""

from __future__ import annotations

import asyncio
import hashlib
import mimetypes
import uuid
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator
from reflux.sdk import h

from reskill.icons import icon

__all__ = ["ATTACH_PREFIX", "DEFAULT_FORMATS", "UPLINK", "UploadConfig", "make_client", "register"]

ATTACH_PREFIX = "upload-"
UPLINK = "upload.attach"
STATE_KEY = "upload_attachments"
DEFAULT_FORMATS = (
    "png",
    "jpg",
    "jpeg",
    "gif",
    "webp",
    "pdf",
    "doc",
    "docx",
    "xls",
    "xlsx",
    "ppt",
    "pptx",
    "csv",
    "txt",
    "md",
)
IMAGE_FORMATS = ("png", "jpg", "jpeg", "gif", "webp")
# Types the standard mimetypes table is not consistent about across hosts; the stored
# Content-Type is always derived from the allowed extension, never the browser's claim.
EXTRA_TYPES = {
    "doc": "application/msword",
    "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "xls": "application/vnd.ms-excel",
    "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "ppt": "application/vnd.ms-powerpoint",
    "pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
    "csv": "text/csv",
    "md": "text/markdown",
}


class UploadConfig(BaseModel):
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
    # Lowercase extensions without the dot: drives both the browser `accept` hint and the
    # handler's refusal (the stored Content-Type comes from the extension, not the browser).
    formats: list[str] = Field(default_factory=lambda: list(DEFAULT_FORMATS))
    max_bytes: int = Field(default=10 * 1024 * 1024, gt=0)
    # The framework's HTTP upload request only resolves the user from an `X-Reflux-Token` header,
    # so cookie (SSO) and dev-mode connections arrive anonymous. True is for token-form logins.
    require_user: bool = False

    @field_validator("formats")
    @classmethod
    def _formats(cls, value: list[str]) -> list[str]:
        cleaned: list[str] = []
        for item in value:
            ext = str(item).strip().lstrip(".").lower()
            if not ext or any(ch in ext for ch in "/\\ "):
                raise ValueError(f"invalid extension in formats: {item!r}")
            if ext not in cleaned:
                cleaned.append(ext)
        if not cleaned:
            raise ValueError("formats must name at least one extension")
        return cleaned


def _session_key(session_id: str) -> str:
    """The connection-state key for one conversation; also the upload loom's node id suffix."""
    return hashlib.sha1(session_id.encode("utf-8")).hexdigest()[:8]


def _normalize(prefix: str) -> str:
    cleaned = prefix.strip("/")
    return f"{cleaned}/" if cleaned else ""


def _extension_of(name: str) -> str:
    base = (name or "").replace("\\", "/").rsplit("/", 1)[-1]
    if "." not in base:
        return ""
    return base.rsplit(".", 1)[-1].strip().lower()


def _safe_name(name: str) -> str:
    """The browser-reported filename reduced to one safe key segment (never a path)."""
    base = name.replace("\\", "/").rsplit("/", 1)[-1]
    cleaned = "".join(ch if (ch.isalnum() or ch in "._-") else "_" for ch in base)
    cleaned = cleaned.strip("._") or "file"
    return cleaned[:120]


def _content_type(name: str) -> str:
    """The stored Content-Type follows the validated extension, never the browser's claim."""
    ext = _extension_of(name)
    if ext in EXTRA_TYPES:
        return EXTRA_TYPES[ext]
    guessed, _encoding = mimetypes.guess_type(name.lower())
    return guessed or "application/octet-stream"


def make_client(config: UploadConfig) -> Any:
    try:
        import boto3
    except ImportError as error:
        raise RuntimeError(
            "the upload extension needs boto3 — `pip install reskill[s3]`"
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


def _link(config: UploadConfig, client: Any, key: str) -> str:
    if config.public_base_url:
        return f"{config.public_base_url.rstrip('/')}/{key}"
    return client.generate_presigned_url(
        "get_object",
        Params={"Bucket": config.bucket, "Key": key},
        ExpiresIn=config.link_expires,
    )


def _markdown(name: str, url: str, kind: str) -> str:
    image = kind.startswith("image/") or _extension_of(name) in IMAGE_FORMATS
    label = name.replace("[", "(").replace("]", ")")
    return f"![{label}]({url})" if image else f"[{label}]({url})"


def register(api) -> None:
    config = api.config(UploadConfig)
    client = make_client(config)
    prefix = _normalize(config.prefix)
    allowed = set(config.formats)
    accept = ",".join(f".{ext}" for ext in config.formats)

    def state_of(ctx: Any) -> dict[str, Any]:
        held = ctx.data.get(STATE_KEY)
        if not isinstance(held, dict):
            held = {}
            ctx.data[STATE_KEY] = held
        return held

    async def upload(request: Any, file: Any) -> Any:
        if config.require_user and request.user is None:
            return 401, "sign-in required"
        ext = _extension_of(file.name)
        if ext not in allowed:
            return 400, (
                f"file type not allowed: .{ext or '?'} "
                f"(allowed: {', '.join(config.formats)})"
            )
        if file.size > config.max_bytes:
            return 413, f"file too large: {file.size} > {config.max_bytes} bytes"
        content_type = _content_type(file.name)
        key = f"{prefix}{uuid.uuid4().hex}-{_safe_name(file.name)}"
        await asyncio.to_thread(
            client.put_object,
            Bucket=config.bucket,
            Key=key,
            Body=file.body,
            ContentType=content_type,
        )
        url = await asyncio.to_thread(_link, config, client, key)
        api.log("upload.stored", key=key, size=file.size, content_type=content_type)
        return {"url": url, "key": key, "type": content_type}

    api.hook("reflux.upload", upload, exclusive=True)

    def attach(ctx: Any, frame: dict) -> None:
        """The composer's change-loom submission: keep or clear this conversation's files."""
        if not isinstance(frame, dict):
            return
        marker = frame.get("id")
        if not isinstance(marker, str) or not marker.startswith(ATTACH_PREFIX):
            return
        data = frame.get("data")
        record = data.get("file") if isinstance(data, dict) else None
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
                    tag="file",
                    accept=accept,
                    multiple=True,
                    classes=["rx-composer-upload"],
                    children=[icon("attach")],
                    slot={'value': {"default": stored} if stored else None},
                ),
                submit=["change"],
                id=f"{ATTACH_PREFIX}{session}",
                classes=["nogrow", "rx-composer-upload-loom"],
                dest={'value': ctx.slot(UPLINK)},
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
            name = str(item.get("name") or "file")
            kind = str(item.get("type") or "")
            if not kind and isinstance(value, dict):
                kind = str(value.get("type") or "")
            links.append(_markdown(name, url, kind))
        return "\n".join(links) if links else None

    api.chat_composer_prefix(prefix_nodes)
    api.chat_composer_prompt(prompt)
