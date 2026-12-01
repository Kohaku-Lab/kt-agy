"""ACP prompt content blocks and the check against ``promptCapabilities``."""

import base64
from typing import Any

from kt_agy.errors import AcpCapabilityError

ContentBlock = dict[str, Any]


def text_block(text: str) -> ContentBlock:
    return {"type": "text", "text": text}


def image_block(
    data: bytes | str, mime_type: str, uri: str | None = None
) -> ContentBlock:
    """An image; ``data`` is raw bytes or already base64 text."""
    encoded = (
        base64.b64encode(data).decode("ascii") if isinstance(data, bytes) else data
    )
    block: ContentBlock = {"type": "image", "data": encoded, "mimeType": mime_type}
    if uri:
        block["uri"] = uri
    return block


def image_from_data_url(url: str) -> ContentBlock:
    """An image block from a ``data:<mime>;base64,<data>`` URL."""
    head, sep, data = url.partition(",")
    if not sep or not head.startswith("data:") or ";base64" not in head:
        raise AcpCapabilityError("Only base64 data: URLs can be sent as images")
    return image_block(data, head[5:].split(";", 1)[0] or "image/png")


def resource_block(
    uri: str,
    *,
    text: str | None = None,
    blob: bytes | None = None,
    mime_type: str | None = None,
) -> ContentBlock:
    """Embedded file contents: exactly one of ``text`` or ``blob``."""
    if (text is None) == (blob is None):
        raise ValueError("resource_block needs exactly one of text or blob")
    resource: dict[str, Any] = {"uri": uri}
    if text is not None:
        resource["text"] = text
    else:
        resource["blob"] = base64.b64encode(blob or b"").decode("ascii")
    if mime_type:
        resource["mimeType"] = mime_type
    return {"type": "resource", "resource": resource}


def resource_link(uri: str, name: str, mime_type: str | None = None) -> ContentBlock:
    block: ContentBlock = {"type": "resource_link", "uri": uri, "name": name}
    if mime_type:
        block["mimeType"] = mime_type
    return block


_NEEDS = {"image": "image", "audio": "audio", "resource": "embeddedContext"}


def check_prompt(blocks: list[ContentBlock], capabilities: dict[str, Any]) -> None:
    """Raise when a block needs a prompt capability the agent did not report."""
    for block in blocks:
        need = _NEEDS.get(str(block.get("type")))
        if need is not None and not capabilities.get(need):
            raise AcpCapabilityError(
                f"agy does not accept {block.get('type')} prompt content"
            )
