"""JsonRpcConnection over a real loopback socket pair."""

import asyncio
import json

import pytest

from kt_agy.acp.rpc import METHOD_NOT_FOUND, JsonRpcConnection, RpcMethodError
from kt_agy.errors import AcpAuthRequired, AcpConnectionClosed, AcpRpcError


class Peer:
    """The far end: reads what the connection sends, writes raw lines back."""

    def __init__(self, reader, writer):
        self.reader = reader
        self.writer = writer

    async def read(self) -> dict:
        return json.loads(await asyncio.wait_for(self.reader.readline(), 5))

    async def write(self, message) -> None:
        text = message if isinstance(message, str) else json.dumps(message)
        self.writer.write(text.encode() + b"\n")
        await self.writer.drain()


@pytest.fixture
async def pair():
    accepted: asyncio.Queue = asyncio.Queue()

    async def on_accept(reader, writer):
        await accepted.put((reader, writer))

    server = await asyncio.start_server(on_accept, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    reader, writer = await asyncio.open_connection("127.0.0.1", port)
    peer = Peer(*await accepted.get())
    trace: list = []
    conn = JsonRpcConnection(reader, writer, trace=lambda d, m: trace.append((d, m)))
    conn.start()
    yield conn, peer, trace
    await conn.aclose()
    peer.writer.close()
    writer.close()
    server.close()


async def test_request_gets_its_own_answer_out_of_order(pair):
    conn, peer, trace = pair
    first = asyncio.create_task(conn.request("a", {"x": 1}))
    second = asyncio.create_task(conn.request("b"))
    sent = [await peer.read(), await peer.read()]
    assert sent[0] == {"jsonrpc": "2.0", "id": 1, "method": "a", "params": {"x": 1}}
    assert "params" not in sent[1]
    await peer.write({"jsonrpc": "2.0", "id": 2, "result": "B"})
    await peer.write({"jsonrpc": "2.0", "id": 1, "result": {"ok": True}})
    assert await first == {"ok": True}
    assert await second == "B"
    assert [d for d, _ in trace] == ["out", "out", "in", "in"]


async def test_error_answers_raise_typed_errors(pair):
    conn, peer, _ = pair
    task = asyncio.create_task(conn.request("x"))
    msg = await peer.read()
    await peer.write(
        {
            "jsonrpc": "2.0",
            "id": msg["id"],
            "error": {"code": -32602, "message": "bad", "data": [1]},
        }
    )
    with pytest.raises(AcpRpcError) as info:
        await task
    assert (info.value.code, info.value.rpc_message, info.value.data) == (
        -32602,
        "bad",
        [1],
    )
    task = asyncio.create_task(conn.request("y"))
    msg = await peer.read()
    await peer.write(
        {
            "jsonrpc": "2.0",
            "id": msg["id"],
            "error": {"code": -32000, "message": "Authentication required"},
        }
    )
    with pytest.raises(AcpAuthRequired) as signed_out:
        await task
    told = {"kind": "sign_in", "command": "agy login"}
    assert signed_out.value.refusal == told


async def test_notifications_keep_order_and_peer_requests_are_answered(pair):
    conn, peer, _ = pair
    seen = []
    conn.on_notification = lambda method, params: seen.append(params["n"])

    async def on_request(method, params):
        if method == "boom":
            raise RuntimeError("handler broke")
        if method == "refuse":
            raise RpcMethodError(METHOD_NOT_FOUND, "nope", {"why": 1})
        return {"echo": params}

    conn.on_request = on_request
    for n in range(20):
        await peer.write({"jsonrpc": "2.0", "method": "note", "params": {"n": n}})
    await peer.write({"jsonrpc": "2.0", "id": "r1", "method": "ask", "params": 5})
    await peer.write({"jsonrpc": "2.0", "id": "r2", "method": "refuse"})
    await peer.write({"jsonrpc": "2.0", "id": "r3", "method": "boom"})
    answers = {m["id"]: m for m in [await peer.read() for _ in range(3)]}
    assert seen == list(range(20))
    assert answers["r1"]["result"] == {"echo": 5}
    assert answers["r2"]["error"] == {
        "code": METHOD_NOT_FOUND,
        "message": "nope",
        "data": {"why": 1},
    }
    assert answers["r3"]["error"]["message"] == "handler broke"


async def test_default_request_handler_refuses(pair):
    conn, peer, _ = pair
    await peer.write({"jsonrpc": "2.0", "id": 9, "method": "terminal/create"})
    answer = await peer.read()
    assert answer["error"]["code"] == METHOD_NOT_FOUND


async def test_bad_lines_are_skipped(pair):
    conn, peer, _ = pair
    task = asyncio.create_task(conn.request("x"))
    msg = await peer.read()
    await peer.write("not json")
    await peer.write("[1]")
    await peer.write({"jsonrpc": "2.0", "id": 999, "result": "stray"})
    await peer.write({"jsonrpc": "2.0", "id": msg["id"], "result": "fine"})
    assert await task == "fine"


async def test_stream_end_fails_waiting_requests_and_later_sends(pair):
    conn, peer, _ = pair
    task = asyncio.create_task(conn.request("x"))
    await peer.read()
    peer.writer.close()
    with pytest.raises(AcpConnectionClosed):
        await asyncio.wait_for(task, 5)
    assert conn.is_closed
    with pytest.raises(AcpConnectionClosed):
        await conn.notify("late")


async def test_request_timeout(pair):
    conn, peer, _ = pair
    with pytest.raises(asyncio.TimeoutError):
        await conn.request("slow", timeout=0.05)
    await peer.read()
