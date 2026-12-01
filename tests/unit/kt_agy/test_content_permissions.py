"""Prompt content builders and permission request handling."""

import pytest

from kt_agy.acp import content as c
from kt_agy.acp import permissions as p
from kt_agy.errors import AcpCapabilityError

AGY_CAPS = {"image": True, "audio": False, "embeddedContext": True}


def test_blocks():
    assert c.text_block("x") == {"type": "text", "text": "x"}
    assert c.image_block(b"ab", "image/png", uri="u") == {
        "type": "image",
        "data": "YWI=",
        "mimeType": "image/png",
        "uri": "u",
    }
    assert c.image_block("QUJD", "image/jpeg")["data"] == "QUJD"
    assert c.image_from_data_url("data:image/webp;base64,QUJD") == {
        "type": "image",
        "data": "QUJD",
        "mimeType": "image/webp",
    }
    assert c.resource_block("file:///b", blob=b"\x00", mime_type="x/y") == {
        "type": "resource",
        "resource": {"uri": "file:///b", "blob": "AA==", "mimeType": "x/y"},
    }
    assert c.resource_link("file:///c", "c")["type"] == "resource_link"


def test_block_errors():
    with pytest.raises(AcpCapabilityError):
        c.image_from_data_url("https://example.com/a.png")
    with pytest.raises(ValueError):
        c.resource_block("u")
    with pytest.raises(ValueError):
        c.resource_block("u", text="a", blob=b"b")


def test_check_prompt_against_agy_capabilities():
    c.check_prompt(
        [
            c.text_block("a"),
            c.image_block(b"x", "image/png"),
            c.resource_block("u", text="t"),
        ],
        AGY_CAPS,
    )
    with pytest.raises(AcpCapabilityError):
        c.check_prompt([{"type": "audio"}], AGY_CAPS)
    with pytest.raises(AcpCapabilityError):
        c.check_prompt([c.image_block(b"x", "image/png")], {})


AGY_REQUEST = {
    "sessionId": "s",
    "toolCall": {"toolCallId": "call_9", "name": "run_command", "status": "pending"},
    "options": [
        {"optionId": "allow", "name": "Allow", "kind": "allow_once"},
        {"optionId": "deny", "name": "Deny", "kind": "reject_once"},
    ],
}


async def test_parse_and_default_handlers():
    request = p.parse_request(AGY_REQUEST)
    assert request.tool_call_id == "call_9"
    assert request.session_id == "s"
    assert (await p.reject_all(request)).to_result() == {
        "outcome": {"outcome": "selected", "optionId": "deny"}
    }
    assert (await p.allow_once(request)).option_id == "allow"
    bare = p.parse_request({"options": [{"optionId": "a", "kind": "allow_always"}]})
    assert (await p.reject_all(bare)).to_result() == {
        "outcome": {"outcome": "cancelled"}
    }
    assert (await p.allow_once(bare)).option_id == "a"
    assert p.parse_request(None).options == []
