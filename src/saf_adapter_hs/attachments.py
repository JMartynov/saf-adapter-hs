"""Attachments of notes, emails and conversation messages: ids, names, sizes and types.
``downloads`` gets the contents."""

from __future__ import annotations

import mimetypes
import re
import unicodedata
from collections.abc import Mapping
from typing import Any

from saf_adapter_sdk import CanonicalAttachmentMeta, CanonicalTicketBundle

#: Property of notes and emails: file ids separated by semicolons (HubSpot's guides).
ATTACHMENT_IDS = "hs_attachment_ids"
_FILE_ID = re.compile(r"[0-9]{1,20}")
#: Not ``mimetypes.guess_type``: that also reads the computer's registry, so results would differ.
_MIME_TYPES = mimetypes.MimeTypes()
_UNKNOWN_MIME = "application/octet-stream"
_MAX_NAME = 120
_EXTENSION = re.compile(r"\.[A-Za-z][A-Za-z0-9]{0,7}\Z")
_SIZE = re.compile(r"[0-9]{1,15}")


def is_file_id(value: str) -> bool:
    """Only a number may become part of a URL."""
    return _FILE_ID.fullmatch(value) is not None


def attachment_ids(props: Mapping[str, Any]) -> list[str]:
    """File ids in order, without duplicates; anything but a number is ignored (it would become
    part of a URL)."""
    parts = (p.strip() for p in str(props.get(ATTACHMENT_IDS) or "").split(";"))
    return list(dict.fromkeys(p for p in parts if is_file_id(p)))


def message_file_ids(message: Mapping[str, Any]) -> list[str]:
    """File ids of a conversation message. A file from a web form is only there: the test portal
    made no e-mail and no note for it (2026-12-26). Links and other attachments are no files."""
    listed = message.get("attachments")
    files = [a for a in listed if isinstance(a, Mapping)] if isinstance(listed, list) else []
    ids = (str(a.get("fileId") or "") for a in files if a.get("type") == "FILE")
    return list(dict.fromkeys(i for i in ids if is_file_id(i)))


def attachment_meta(file_id: str, file: Mapping[str, Any] | None) -> CanonicalAttachmentMeta:
    """``file``: the answer of ``GET /files/v3/files/{fileId}``; ``None`` when it was not read."""
    if file is None:
        name, size = f"file {file_id} (name and size not read)", "0"
    else:
        name, size = _file_name(file), str(file.get("size"))
    return CanonicalAttachmentMeta(
        attachment_id=file_id,
        filename=name,
        mime=_MIME_TYPES.guess_type(name)[0] or _UNKNOWN_MIME,
        size_bytes=int(size) if _SIZE.fullmatch(size) else 0,
    )


def _visible(value: Any) -> str:
    """One line without control, direction or other hidden characters: the sender chose the name."""
    text = "" if value is None else str(value)
    hidden = ("Cc", "Cf", "Cs")
    return " ".join("".join(" " if unicodedata.category(c) in hidden else c for c in text).split())


def _file_name(file: Mapping[str, Any]) -> str:
    name, extension = _visible(file.get("name")) or "unnamed file", _visible(file.get("extension"))
    if extension and not name.lower().endswith(f".{extension.lower()}"):
        name = f"{name}.{extension}"
    return name


def with_short_names(bundle: CanonicalTicketBundle) -> CanonicalTicketBundle:
    """A long file name is left out, not cut: a cut could split a card number, and the core would
    not recognise the rest (core issue 147). The whole name stays in ``untrimmed``."""
    short = [a.model_copy(update={"filename": _short_name(a.filename)}) for a in bundle.attachments]
    if short == bundle.attachments:
        return bundle
    whole = bundle.untrimmed or bundle
    return bundle.model_copy(update={"attachments": short, "untrimmed": whole})


def _short_name(name: str) -> str:
    """At most ``_MAX_NAME`` characters; the file extension stays."""
    if len(name) <= _MAX_NAME:
        return name
    ending = _EXTENSION.search(name)
    return f"long name, {len(name)} characters{ending[0] if ending else ''}"
