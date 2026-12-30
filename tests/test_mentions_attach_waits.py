# Copyright (c) 2025-2026 Datalayer, Inc.
#
# BSD 3-Clause License

"""A bridge tells the runtime the waits it holds open, on the session's socket.

The runtime reads an attached agent's presence from these alone
(`mentions.safeguards`): a bridge that is up with nobody waiting says none.
The socket is a stand-in; nothing sleeps.
"""

from __future__ import annotations

import asyncio
import json
import time
from typing import Any, AsyncIterator, Awaitable, Callable, Dict, List

import pytest

from agent_teams.mentions.attach import AttachRefused, Bridge, ask_waits, waits_path
from agent_teams.mentions.contract import (
    ATTACHED_WAITS,
    MENTION_OP,
    WAIT_FRAME,
    wait_frame,
    waits_of,
)
from agent_teams.mentions.invites import Grant

AGENT = "01JLEAD000000000000000000A"
SESSION = "01JSESSION0000000000000000"
ATTACHED = "01JATTACHED000000000000000"


def _grant() -> Grant:
    return Grant.of(
        {
            "access_token": "att-1",
            "expires_in": 900,
            "exp": time.time() + 900,
            "invite": {
                "uid": "01JINVITE00000000000000000",
                "session": f"{AGENT}:{SESSION}",
                "sponsor": {"uid": "ann", "name": "Ann"},
                "client": "codex",
                "agent_uid": ATTACHED,
                "expires": "2030-01-01T00:00:00+00:00",
                "revoked": False,
            },
            "agent": {"uid": ATTACHED, "name": "Codex", "emoji": "", "client": "codex"},
        }
    )


class Sockets:
    """The session's socket, as the host's `listen` reads it: what was sent
    on each connection, and the ops a test hands the bridge.
    """

    def __init__(self) -> None:
        self.sent: List[List[Dict[str, Any]]] = []
        self.ops: "asyncio.Queue[Any]" = asyncio.Queue()

    async def listen(
        self,
        base: str,
        token: str,
        session_uid: str,
        *,
        opened: Callable[[Callable[[str], Awaitable[None]]], Awaitable[None]],
        **how: Any,
    ) -> AsyncIterator[Dict[str, Any]]:
        frames: List[Dict[str, Any]] = []
        self.sent.append(frames)

        async def send(text: str) -> None:
            frames.append(json.loads(text))

        await opened(send)
        while True:
            op = await self.ops.get()
            if op is None:
                return
            yield op


async def _settled() -> None:
    """Let what was scheduled run: no time passes."""
    for _ in range(5):
        await asyncio.sleep(0)


def _mention(uid: str) -> Dict[str, Any]:
    return {
        MENTION_OP: {
            "uid": uid,
            "to": ATTACHED,
            "text": "Look at the failing test.",
            "by": "Ada",
            "session": f"{AGENT}:{SESSION}",
            "deadline": "2100-01-01T00:00:00+00:00",
        }
    }


@pytest.fixture
def sockets(mentions_host: Any) -> Sockets:
    held = Sockets()
    mentions_host.listen = held.listen
    return held


def test_the_frame_is_one_small_line_and_what_is_not_one_is_refused() -> None:
    assert json.loads(wait_frame(2)) == {"t": WAIT_FRAME, "open": 2}
    assert len(wait_frame(ATTACHED_WAITS)) < 32
    assert waits_of(wait_frame(0)) == 0 and waits_of(wait_frame(3)) == 3
    # More waits than a socket holds are said as the most it holds.
    assert waits_of(wait_frame(10_000)) == ATTACHED_WAITS
    # Written with escapes, it is the same frame: read as one.
    assert waits_of('{"t":"\\u0077ait","open":1}') == 1
    assert waits_of('{"\\u0074":"wai\\u0074","open":2}') == 2
    assert waits_of('{"t":"p\\u006fng"}') is None
    # Any other frame is not one: read no further.
    assert waits_of('{"t":"pong"}') is None
    assert waits_of('{"t":"action","action":{"name":"wait"}}') is None
    for bad in (
        '{"t":"wait"}',
        '{"t":"wait","open":-1}',
        '{"t":"wait","open":true}',
        '{"t":"wait","open":"1"}',
        '{"t":"wait","open":1.5}',
        f'{{"t":"wait","open":{ATTACHED_WAITS + 1}}}',
        '{"t":"wait","open":1',
    ):
        with pytest.raises(ValueError):
            waits_of(bad)


def test_a_bridge_up_with_nobody_waiting_says_no_wait(sockets: Sockets) -> None:
    async def run() -> None:
        bridge = Bridge("http://rt", _grant(), renew=None, key=None)  # type: ignore[arg-type]
        listening = asyncio.ensure_future(bridge._listen())
        await _settled()
        assert sockets.sent == [[]]
        listening.cancel()

    asyncio.run(asyncio.wait_for(run(), 10))


def test_each_wait_is_said_as_it_opens_and_as_it_closes(sockets: Sockets) -> None:
    async def run() -> None:
        bridge = Bridge("http://rt", _grant(), renew=None, key=None)  # type: ignore[arg-type]
        listening = asyncio.ensure_future(bridge._listen())
        await _settled()
        first = asyncio.ensure_future(bridge.next_mention(None))
        await _settled()
        assert sockets.sent == [[{"t": WAIT_FRAME, "open": 1}]]
        second = asyncio.ensure_future(bridge.next_mention(None))
        await _settled()
        # One mention: one wait takes it and closes, the other stays open.
        await sockets.ops.put(_mention("m1"))
        await _settled()
        assert first.done() != second.done()
        assert [frame["open"] for frame in sockets.sent[0]] == [1, 2, 1]
        for wait in (first, second):
            wait.cancel()
        await _settled()
        assert [frame["open"] for frame in sockets.sent[0]] == [1, 2, 1, 0]
        listening.cancel()

    asyncio.run(asyncio.wait_for(run(), 10))


def test_a_wait_answered_at_once_says_nothing(sockets: Sockets) -> None:
    async def run() -> None:
        bridge = Bridge("http://rt", _grant(), renew=None, key=None)  # type: ignore[arg-type]
        listening = asyncio.ensure_future(bridge._listen())
        await sockets.ops.put(_mention("m1"))
        await _settled()
        # The mention is held already, and a wait of no time waits for nothing.
        assert (await bridge.next_mention(None))["uid"] == "m1"  # type: ignore[index]
        assert await bridge.next_mention(0) is None
        await _settled()
        assert sockets.sent == [[]]
        listening.cancel()

    asyncio.run(asyncio.wait_for(run(), 10))


def test_a_socket_connected_again_is_told_the_waits_open_then(sockets: Sockets) -> None:
    async def run() -> None:
        bridge = Bridge("http://rt", _grant(), renew=None, key=None)  # type: ignore[arg-type]
        listening = asyncio.ensure_future(bridge._listen())
        await _settled()
        wait = asyncio.ensure_future(bridge.next_mention(None))
        await _settled()
        # The socket closes and is connected again while the wait goes on.
        await sockets.ops.put(None)
        await _settled()
        assert listening.done()
        again = asyncio.ensure_future(bridge._listen())
        await _settled()
        assert sockets.sent == [
            [{"t": WAIT_FRAME, "open": 1}],
            [{"t": WAIT_FRAME, "open": 1}],
        ]
        wait.cancel()
        await _settled()
        assert sockets.sent[1][-1] == {"t": WAIT_FRAME, "open": 0}
        again.cancel()

    asyncio.run(asyncio.wait_for(run(), 10))


def test_a_local_wait_whose_caller_left_is_closed_at_once_and_takes_no_mention(
    sockets: Sockets, tmp_path: Any
) -> None:
    async def run() -> None:
        bridge = Bridge("http://rt", _grant(), renew=None, key=None)  # type: ignore[arg-type]
        listening = asyncio.ensure_future(bridge._listen())
        path = waits_path(tmp_path, bridge.session_uid)
        server = await bridge.serve_waits(tmp_path)
        reader, writer = await asyncio.open_unix_connection(str(path))
        writer.write(b'{"wait": 3600}\n')
        await writer.drain()
        for _ in range(200):
            if bridge.waits == 1:
                break
            await asyncio.sleep(0.005)
        assert bridge.waits == 1
        assert sockets.sent[0] == [{"t": WAIT_FRAME, "open": 1}]
        # `agent sessions wait` is killed: its wait is counted no more, at
        # once, long before the hour it asked for.
        writer.close()
        await writer.wait_closed()
        for _ in range(200):
            if bridge.waits == 0:
                break
            await asyncio.sleep(0.005)
        assert bridge.waits == 0
        await _settled()
        assert sockets.sent[0][-1] == {"t": WAIT_FRAME, "open": 0}
        # A mention that comes then stays for the next wait.
        await sockets.ops.put(_mention("m1"))
        await _settled()
        assert [one["uid"] for one in bridge.waiting] == ["m1"]
        assert (await bridge.next_mention(0))["uid"] == "m1"  # type: ignore[index]
        server.close()
        listening.cancel()

    asyncio.run(asyncio.wait_for(run(), 10))


def test_a_mention_taken_for_a_caller_that_left_is_kept_for_the_next_wait(
    sockets: Sockets,
) -> None:
    async def run() -> None:
        bridge = Bridge("http://rt", _grant(), renew=None, key=None)  # type: ignore[arg-type]
        bridge.heard(_mention("m1")[MENTION_OP])
        bridge.heard(_mention("m2")[MENTION_OP])
        taken = await bridge.next_mention(0)
        assert taken is not None and taken["uid"] == "m1"
        # Its caller was gone when it was to be written: back, first in line.
        bridge.give_back(taken)
        assert [one["uid"] for one in bridge.waiting] == ["m1", "m2"]
        assert (await bridge.next_mention(0))["uid"] == "m1"  # type: ignore[index]

    asyncio.run(asyncio.wait_for(run(), 10))


def test_a_wait_is_asked_in_the_folder_its_bridge_serves_in(
    sockets: Sockets, tmp_path: Any
) -> None:
    async def run() -> None:
        bridge = Bridge("http://rt", _grant(), renew=None, key=None)  # type: ignore[arg-type]
        server = await bridge.serve_waits(tmp_path)
        assert waits_path(tmp_path, bridge.session_uid).exists()
        # The one bridge of the folder answers a wait that names no session.
        assert await ask_waits(tmp_path, drain=True) == {"mentions": []}
        assert await ask_waits(tmp_path, bridge.address, drain=True) == {"mentions": []}
        # Another folder holds no bridge: nothing is looked for elsewhere.
        with pytest.raises(AttachRefused, match="No agent is attached on this machine"):
            await ask_waits(tmp_path / "elsewhere", drain=True)
        server.close()

    asyncio.run(asyncio.wait_for(run(), 10))
