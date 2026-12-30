# Copyright (c) 2025-2026 Datalayer, Inc.
#
# BSD 3-Clause License

"""The bridge between a session and a person's own agent on its sponsor's machine.

``agent sessions attach <address> --client <client>`` runs it for Claude
Code, Codex or VS Code (`mentions.attach_tools` speaks MCP to them over
stdio). It holds the session's ui socket with the attached token (the
host's `listen`, what ``agent sessions join`` reads), and:

- keeps each mention handed to its agent (the ``team_mention`` op whose
  ``to`` is its uid), once, until it is answered or its deadline passes;
- hands the next one to whoever waits (`next_mention`): the agent's
  ``session_wait`` tool, ``agent sessions wait`` (a hook) through a local
  socket (`serve_waits`: a wait whose caller left is closed at once, and
  a mention taken for it is kept for the next), or the channel push of
  Claude Code;
- reads the session from a cursor (`read`) and posts in it (`post`), the
  answer to a mention replying to it, once.

The bridge tells the runtime the waits it holds open (`next_mention`), on
the socket it holds already (`contract.WAIT_FRAME`: one small frame when
the number changes, the number said again to a socket connected again): the
runtime reads the agent's presence from them, so a bridge that is up with
nobody waiting makes nobody present. No connection and no timer is added.

Nothing polls: mentions are pushed on the socket and waiters are woken.

**What it presents.** The attached token is bound to the key of this
machine (`proofs.MachineKey`), and is useless without it: each read and
each post carries a new proof signed by the key (``Authorization: DPoP``),
and the socket's hello a proof over the nonce the runtime sent on that
connection. The token lives `ATTACHED_TOKEN_S` (five minutes); a minute
before it ends the bridge asks ai-agents for the next one with the key
alone, and says it on the socket it holds, which stays open: nothing is
missed and nothing connects again. The bridge holds nobody's sign-in. An
invite revoked, expired or removed is refused at the next renewal, which
stops the bridge, its reason said; the runtime closes the socket when the
token ends.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import time
from collections import deque
from datetime import datetime
from pathlib import Path
from typing import Any, Awaitable, Callable, Deque, Dict, List, Optional, Set, cast

from .contract import MENTION_OP, AttachedMention, wait_frame
from .host import host
from .invites import Grant

__all__ = [
    "AttachRefused",
    "Bridge",
    "RECONNECTS",
    "RENEW_EARLY_S",
    "RENEW_RETRY_S",
    "WAIT_MAX_S",
    "ask_waits",
    "attached_dir",
    "waits_path",
]

logger = logging.getLogger(__name__)

#: How long before its end the attached token is renewed, in seconds.
RENEW_EARLY_S = 60.0

#: How long before a renewal ai-agents did not answer is asked again, in seconds.
RENEW_RETRY_S = 5.0

#: The longest one wait answers in (an agent's tool call times out at 60 s).
WAIT_MAX_S = 50.0

#: How many times in a row a closed socket is connected again.
RECONNECTS = 3

#: The close codes of a token the runtime refuses: once more after a renewal, then stop.
REFUSED_CODES = (4401, 4403)


class AttachRefused(RuntimeError):
    """The runtime refused the attached agent, or the bridge stopped: in a sentence.

    Parameters
    ----------
    said : str
        The sentence.
    status : int
        The status the runtime answered, ``0`` for none.
    """

    def __init__(self, said: str, status: int = 0) -> None:
        super().__init__(said)
        self.status = status


def _deadline_of(mention: AttachedMention) -> float:
    """When a mention's answer is due, epoch seconds; never for a deadline unsaid."""
    try:
        return datetime.fromisoformat(str(mention.get("deadline") or "")).timestamp()
    except ValueError:
        return float("inf")


class Bridge:
    """
    One attached agent in one session, on its sponsor's machine.

    Parameters
    ----------
    base : str
        The address of the runtime that holds the session.
    grant : Grant
        The attached token, and what it is for.
    renew : callable
        ``await renew() -> Grant``: the next token, asked of ai-agents with the machine key.
    key : agent_teams.mentions.proofs.MachineKey
        This machine's key: what the token is bound to, and what signs each proof.
    http : httpx.AsyncClient, optional
        The client the runtime is called with (a test's).
    connect : callable, optional
        The socket's ``connect`` (a test's).
    clock : callable
        The wall clock, epoch seconds.
    """

    def __init__(
        self,
        base: str,
        grant: Grant,
        renew: Callable[[], Awaitable[Grant]],
        key: Any,
        *,
        http: Optional[Any] = None,
        connect: Optional[Callable[..., Any]] = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.base = base.rstrip("/")
        self.grant = grant
        self._renew = renew
        self._key = key
        self._http = http
        self._connect = connect
        self._clock = clock
        agent, _, session = grant.address.partition(":")
        self.session_uid = session
        self.url = f"{self.base}/api/v1/agents/{agent}/sessions/{session}"
        #: The mentions handed and not yet taken by a waiter, oldest first.
        self.waiting: Deque[AttachedMention] = deque()
        #: Every mention heard, by uid: one is kept once.
        self.known: Set[str] = set()
        #: The mentions answered here.
        self.answered: Set[str] = set()
        #: The id of the last message read (`read`): the next read starts after it.
        self.cursor = ""
        #: Why the bridge stopped, ``""`` while it runs.
        self.stopped = ""
        #: Told of each mention as it comes (the channel push).
        self.pushers: List[Callable[[AttachedMention], Awaitable[None]]] = []
        self._arrived = asyncio.Event()
        #: The waits open now (`next_mention`), told to the runtime as they change.
        self.waits = 0
        self._waits_changed = asyncio.Event()
        #: The open socket: what writes a frame on it, and the nonce the
        #: runtime sent on it. ``None`` and ``""`` while none is open.
        self._send: Optional[Callable[[str], Awaitable[None]]] = None
        self._nonce = ""

    @property
    def agent_uid(self) -> str:
        """The attached agent's ULID."""
        return str(self.grant.agent["uid"]).upper()

    @property
    def address(self) -> str:
        """The session's address."""
        return self.grant.address

    # --- mentions --------------------------------------------------------------------------

    def heard(self, mention: Any) -> bool:
        """
        Keep a mention the socket told, when it is this agent's, new and not late.

        Parameters
        ----------
        mention : dict
            The op's `AttachedMention`.

        Returns
        -------
        bool
            Whether it was kept.
        """
        if not isinstance(mention, dict):
            return False
        kept = cast(AttachedMention, mention)
        uid = str(kept.get("uid") or "")
        if (
            not uid
            or str(kept.get("to") or "").upper() != self.agent_uid
            or uid in self.known
            or _deadline_of(kept) <= self._clock()
        ):
            return False
        self.known.add(uid)
        self.waiting.append(kept)
        self._arrived.set()
        for push in self.pushers:
            asyncio.ensure_future(push(kept))
        return True

    def _drop_late(self) -> None:
        """Let go of the mentions whose deadline passed, or answered already."""
        now = self._clock()
        self.waiting = deque(
            one
            for one in self.waiting
            if _deadline_of(one) > now and one["uid"] not in self.answered
        )

    async def next_mention(
        self, timeout: Optional[float] = WAIT_MAX_S
    ) -> Optional[AttachedMention]:
        """
        The next mention not yet taken, as soon as there is one.

        Parameters
        ----------
        timeout : float or None
            How long to wait, in seconds; ``None`` for as long as the bridge runs.

        Returns
        -------
        AttachedMention or None
            The mention, taken; ``None`` when none came in time.
        """
        loop = asyncio.get_running_loop()
        end = None if timeout is None else loop.time() + max(0.0, timeout)
        # A wait is open from here to its return: the runtime is told the
        # number when it changed (`_tell_waits`), so one answered at once,
        # which never yields, says nothing.
        self.waits += 1
        self._waits_changed.set()
        try:
            while True:
                if self.stopped:
                    raise AttachRefused(self.stopped)
                self._drop_late()
                if self.waiting:
                    return self.waiting.popleft()
                self._arrived.clear()
                if end is None:
                    await self._arrived.wait()
                    continue
                left = end - loop.time()
                if left <= 0:
                    return None
                try:
                    await asyncio.wait_for(self._arrived.wait(), left)
                except asyncio.TimeoutError:
                    return None
        finally:
            self.waits -= 1
            self._waits_changed.set()

    async def _tell_waits(self, send: Callable[[str], Awaitable[None]]) -> None:
        """Tell one socket the waits open, each time the number changed: a
        new socket holds none, so one connected again is told the number
        open then. One frame per change, never per wait: several changes
        heard at once are told as the last.
        """
        told = 0
        try:
            while True:
                self._waits_changed.clear()
                if self.waits != told:
                    told = self.waits
                    await send(wait_frame(told))
                    continue
                await self._waits_changed.wait()
        except asyncio.CancelledError:
            raise
        except Exception as error:  # noqa: BLE001 - the socket closed: the next one is told
            logger.debug("The waits were not told: %s", error)

    def give_back(self, mention: AttachedMention) -> None:
        """
        Keep a mention a wait took for a caller that left before it was
        handed over: first in line again, for the next wait.

        Parameters
        ----------
        mention : AttachedMention
            The mention taken.
        """
        self.waiting.appendleft(mention)
        self._arrived.set()

    def drain(self) -> List[AttachedMention]:
        """
        Every mention not yet taken, taken now, without waiting.

        Returns
        -------
        list of AttachedMention
            Oldest first.
        """
        self._drop_late()
        taken = list(self.waiting)
        self.waiting.clear()
        return taken

    # --- the runtime ----------------------------------------------------------------------

    async def _request(self, method: str, path: str, **kwargs: Any) -> Any:
        """One call to the session's routes with the attached token and a
        new proof by the machine key, for this method and this route."""
        import httpx

        from .proofs import http_proof

        url = f"{self.url}{path}"
        token = self.grant.token
        headers = {
            "Authorization": f"DPoP {token}",
            "DPoP": http_proof(self._key, method=method, url=url, token=token),
        }
        if self._http is None:
            # One client for the bridge's life: its connection is kept, no
            # handshake per read or post.
            self._http = httpx.AsyncClient(timeout=30.0)
        try:
            return await self._http.request(method, url, headers=headers, **kwargs)
        except httpx.HTTPError as error:
            raise AttachRefused(
                f"The session's runtime did not answer: {error}"
            ) from None

    @staticmethod
    def _refusal(response: Any) -> AttachRefused:
        try:
            detail = (response.json() or {}).get("detail")
        except ValueError:
            detail = None
        return AttachRefused(
            str(detail or f"The runtime answered {response.status_code}.")[:300],
            response.status_code,
        )

    async def read(self, since: Optional[str] = None) -> Dict[str, Any]:
        """
        What was said in the session after a message, bounded by the runtime.

        Parameters
        ----------
        since : str or None
            The id of the last message read; ``None`` for the bridge's cursor,
            ``""`` for the latest messages.

        Returns
        -------
        dict
            ``{address, state, messages, last, more}``, and ``reset`` when the
            message read last is gone (410) and the latest were read instead.
        """
        if self.stopped:
            raise AttachRefused(self.stopped)
        after = self.cursor if since is None else since
        response = await self._request(
            "GET", "/messages", params={"since": after} if after else None
        )
        reset = False
        if response.status_code == 410:
            reset = True
            response = await self._request("GET", "/messages")
        if response.status_code >= 300:
            raise self._refusal(response)
        said = dict(response.json() or {})
        self.cursor = str(said.get("last") or self.cursor)
        if reset:
            said["reset"] = True
        return said

    async def post(self, text: str, reply_to: str = "") -> Dict[str, Any]:
        """
        Post in the session as the attached agent; answering a mention, once.

        Parameters
        ----------
        text : str
            What it says.
        reply_to : str
            The uid of the mention it answers, ``""`` for none.

        Returns
        -------
        dict
            ``{id, replayed}``.
        """
        if self.stopped:
            raise AttachRefused(self.stopped)
        body: Dict[str, Any] = {"text": text}
        if reply_to:
            body["external_event_id"] = reply_to
        response = await self._request("POST", "/messages", json=body)
        if response.status_code >= 300:
            raise self._refusal(response)
        if reply_to:
            self.answered.add(reply_to)
            self.waiting = deque(m for m in self.waiting if m["uid"] != reply_to)
        return dict(response.json() or {})

    async def aclose(self) -> None:
        """Close the client the runtime is called with."""
        if self._http is not None:
            with contextlib.suppress(Exception):
                await self._http.aclose()

    # --- the socket -----------------------------------------------------------------------

    def _prove(self, nonce: str) -> str:
        """The hello's credential on a socket that just sent `nonce`: the
        current token and a proof over that nonce, by the machine key."""
        from .presented import joined
        from .proofs import hello_proof

        self._nonce = nonce
        token = self.grant.token
        return joined(token, hello_proof(self._key, nonce=nonce, token=token))

    async def _say_renewed(self) -> None:
        """Say the renewed token on the open socket, with a proof over its
        nonce: the socket stays open past the token it said hello with. With
        no socket open, the next hello says it."""
        from .presented import renew_frame
        from .proofs import hello_proof

        send, nonce = self._send, self._nonce
        if send is None or not nonce:
            return
        token = self.grant.token
        with contextlib.suppress(Exception):  # a socket closing: the next hello says it
            await send(renew_frame(token, hello_proof(self._key, nonce=nonce, token=token)))

    async def _renewed(self) -> None:
        """Ask ai-agents for the next token, with the machine key. A refusal
        is raised: the invite stands no more. ai-agents not answering, or
        not able to decide just now (no status, 429, 5xx), decides nothing:
        it is asked again every `RENEW_RETRY_S` while the token held still
        stands, then raised.
        """
        from .invites import InvitesRefused

        while True:
            try:
                self.grant = await self._renew()
                return
            except InvitesRefused as refused:
                undecided = refused.status in (0, 429) or refused.status >= 500
                if not undecided or self._clock() + RENEW_RETRY_S >= self.grant.exp:
                    raise
            await asyncio.sleep(RENEW_RETRY_S)

    async def _listen(self) -> None:
        """Read the session's socket with the current token, keeping the
        mentions, and telling it the waits open (`_tell_waits`).
        """
        telling: List["asyncio.Task[None]"] = []

        async def opened(send: Callable[[str], Awaitable[None]]) -> None:
            # Welcomed, once per connection: the one before is told no more.
            for one in telling:
                one.cancel()
            self._send = send
            telling[:] = [asyncio.ensure_future(self._tell_waits(send))]

        try:
            async for body in host().listen(
                self.base,
                "",
                self.session_uid,
                channel="",
                connect=self._connect,
                opened=opened,
                prove=self._prove,
            ):
                if MENTION_OP in body:
                    self.heard(body[MENTION_OP])
        finally:
            self._send, self._nonce = None, ""
            for one in telling:
                one.cancel()

    async def run(self) -> None:
        """
        Hold the socket until the invite stands no more. A minute before
        the token ends the next one is asked of ai-agents with the machine
        key and said on the open socket. A socket that closes is connected
        again after a renewal (which ai-agents refuses once the invite is
        revoked, expired or removed, or its sponsor let out), `RECONNECTS`
        times in a row at most. Why it stopped is kept in `stopped`, and
        every waiter woken.
        """
        from .invites import InvitesRefused

        SaidRefused = host().listen_refused  # noqa: N806 - an exception's class

        failures = 0
        listening: Optional["asyncio.Future[None]"] = None
        started = self._clock()
        try:
            while True:
                if listening is None:
                    listening = asyncio.ensure_future(self._listen())
                    started = self._clock()
                renew_in = self.grant.exp - RENEW_EARLY_S - self._clock()
                done, _ = await asyncio.wait({listening}, timeout=max(0.0, renew_in))
                if listening in done:
                    why = listening.exception()
                    listening = None
                    failures = 1 if self._clock() - started > 60.0 else failures + 1
                    refused = getattr(why, "code", None) in REFUSED_CODES
                    # A token renewed a moment ago and refused still: the
                    # runtime will not let it in, however often asked.
                    if failures > RECONNECTS or (refused and failures > 1):
                        raise AttachRefused(str(why or "The session's socket closed."))
                    # Stands it still? ai-agents says it, then the socket again.
                    await self._renewed()
                    await asyncio.sleep(min(2.0**failures, 10.0))
                    continue
                await self._renewed()
                if self.grant.exp - RENEW_EARLY_S <= self._clock():
                    # A token that ends within the minute: the invite's last.
                    await asyncio.sleep(max(1.0, self.grant.exp - self._clock()))
                await self._say_renewed()
        except (AttachRefused, SaidRefused, InvitesRefused) as refused:
            self.stopped = f"Attached no more to session {self.address}: {refused}"
            logger.warning(self.stopped)
        finally:
            if listening is not None:
                listening.cancel()
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await listening
            self._arrived.set()

    # --- the local socket of `agent sessions wait` -----------------------------------------

    async def serve_waits(self, folder: Path) -> Any:
        """
        Answer ``agent sessions wait`` on a local socket, only this user's.

        Parameters
        ----------
        folder : Path
            The folder the socket is served in (`waits_path`), the one
            `ask_waits` is given: short, a local socket's path being
            bounded by the system, and the user's own.

        Returns
        -------
        asyncio.AbstractServer
            The server, serving.
        """
        where = waits_path(folder, self.session_uid)
        where.parent.mkdir(parents=True, exist_ok=True)
        os.chmod(where.parent, 0o700)
        with contextlib.suppress(FileNotFoundError):
            where.unlink()

        async def answer(
            reader: asyncio.StreamReader, writer: asyncio.StreamWriter
        ) -> None:
            taken: Optional[AttachedMention] = None
            try:
                asked = json.loads((await reader.readline()) or b"{}")
                if asked.get("drain"):
                    said: Dict[str, Any] = {"mentions": self.drain()}
                else:
                    # A caller sends its one line, then reads: whatever
                    # comes next on its side is its end. A wait whose
                    # caller left is cancelled then, so it is counted no
                    # more and takes no mention.
                    waiter = asyncio.ensure_future(
                        self.next_mention(float(asked.get("wait") or WAIT_MAX_S))
                    )
                    left = asyncio.ensure_future(reader.read(1))
                    try:
                        await asyncio.wait(
                            {waiter, left}, return_when=asyncio.FIRST_COMPLETED
                        )
                    finally:
                        left.cancel()
                        if not waiter.done():
                            waiter.cancel()
                            with contextlib.suppress(
                                asyncio.CancelledError, AttachRefused
                            ):
                                await waiter
                    if waiter.cancelled():
                        writer.close()
                        return
                    taken = waiter.result()
                    if left.done() and not left.cancelled():
                        # Taken as its caller left: kept for the next wait.
                        if taken is not None:
                            self.give_back(taken)
                        writer.close()
                        return
                    said = {"mentions": [taken] if taken else []}
            except AttachRefused as refused:
                said = {"mentions": [], "stopped": str(refused)}
            except ValueError:
                said = {"mentions": [], "stopped": "A wait is one JSON line."}
            try:
                writer.write((json.dumps(said) + "\n").encode("utf-8"))
                await writer.drain()
            except (ConnectionError, OSError):
                # Never read by its caller: kept for the next wait.
                if taken is not None:
                    self.give_back(taken)
            writer.close()

        server = await asyncio.start_unix_server(answer, path=str(where))
        os.chmod(where, 0o600)
        return server


def attached_dir() -> Path:
    """Where the agents attached on this machine keep what outlives a run (a
    driven agent's conversation): never a socket, whose folder is said."""
    return Path.home() / ".datalayer" / "agent-runtimes" / "attached"


def waits_path(folder: Path, session_uid: str) -> Path:
    """
    The local socket of the bridge attached to a session.

    Parameters
    ----------
    folder : Path
        The folder the bridges of this machine serve in.
    session_uid : str
        The session's ULID.

    Returns
    -------
    Path
        ``<folder>/<SESSION_ULID>.sock``.
    """
    return folder / f"{session_uid.upper()}.sock"


async def ask_waits(
    folder: Path,
    session_uid: str = "",
    *,
    drain: bool = False,
    wait: float = WAIT_MAX_S,
) -> Dict[str, Any]:
    """
    Ask the bridge of a session for its next mention, or all it holds.

    Parameters
    ----------
    folder : Path
        The folder the bridges of this machine serve in (`Bridge.serve_waits`).
    session_uid : str
        The session; ``""`` when one bridge alone runs on this machine.
    drain : bool
        Take every mention it holds, without waiting.
    wait : float
        How long to wait for one, in seconds.

    Returns
    -------
    dict
        ``{mentions: [...]}``, and ``stopped`` when the bridge stopped.

    Raises
    ------
    AttachRefused
        No bridge runs for it, or several run and none is named.
    """
    if session_uid:
        path = waits_path(folder, session_uid.rpartition(":")[2])
    else:
        found = sorted(folder.glob("*.sock")) if folder.exists() else []
        if len(found) != 1:
            raise AttachRefused(
                "No agent is attached on this machine: `agent sessions attach <address>`."
                if not found
                else "Several sessions have an agent attached here: name one with --session."
            )
        path = found[0]
    try:
        reader, writer = await asyncio.open_unix_connection(str(path))
    except (FileNotFoundError, ConnectionRefusedError):
        raise AttachRefused(
            f"No agent is attached to session {path.stem} on this machine."
        ) from None
    asked: Dict[str, Any] = {"drain": True} if drain else {"wait": wait}
    writer.write((json.dumps(asked) + "\n").encode("utf-8"))
    await writer.drain()
    said = json.loads((await reader.readline()) or b"{}")
    writer.close()
    return dict(said)
