# Copyright (c) 2025-2026 Datalayer, Inc.
#
# BSD 3-Clause License

"""What holds the sessions a team of agents talks in: the host of the mentions.

This package decides who may be named, routes a mention to the agent it
names, quotes it, and posts the answer back. It holds no session: the
runtime that does (agent-runtimes) says so here, as one `Host`, and
everything in this package that needs the session's plumbing asks it. The
dependency goes one way: the host imports this package, never the reverse.

A host is found once per process, when the first mention needs it, through
the entry point group `HOST_GROUP` (as the ``agent`` CLI finds ``agent
teams``): installing a runtime that declares one is all it takes. `serve`
says one outright (a test's stand-in, or a host with no entry point).
Without a host nothing runs: `NotHosted`, in a sentence.
"""

from __future__ import annotations

from typing import (
    Any,
    AsyncIterator,
    Awaitable,
    ContextManager,
    List,
    Mapping,
    Optional,
    Protocol,
    Set,
    Tuple,
    Type,
)

from .contract import AgentWorking, AttachedMention, Mentionable, MentionMetadata
from .tokens import KEYS_PATH, MentionToken

__all__ = [
    "HOST_GROUP",
    "Host",
    "NoSessionKeys",
    "NotHosted",
    "Turns",
    "forget",
    "host",
    "serve",
    "session_keys_url",
]

#: The entry point group a runtime declares its `Host` in: a callable that
#: answers it.
HOST_GROUP = "agent_teams.mentions.host"


class NotHosted(RuntimeError):
    """No runtime holds the sessions: nothing to route a mention in."""


class NoSessionKeys(RuntimeError):
    """The runtime was not told where ai-agents publishes its session keys:
    no token ai-agents signs can be read here, so none is taken."""


class Turns(Protocol):
    """The turns run once each: a mention of an agent in a message runs it once."""

    def key_of(self, caller: Any, source: str, event_id: str) -> Any:
        """Say the key a turn is kept under."""
        ...

    def recall(self, key: Any) -> Awaitable[Any]:
        """Read back a turn kept under ``key`` by another process."""
        ...

    def claim(self, key: Any, **said: Any) -> Tuple[Any, bool]:
        """Take the turn: ``(turn, known)``, ``known`` when it ran already."""
        ...

    def keep(self, key: Any, turn: Any) -> Awaitable[Any]:
        """Keep how the turn ended."""
        ...

    def release(self, key: Any) -> Awaitable[Any]:
        """Let go of a turn that could not be kept."""
        ...


class Host(Protocol):
    """
    The runtime's side of a team's session, as this package calls it.

    ``live`` is a session the runtime holds (its ``uid``, ``address``,
    ``agent_uid``, ``agent_name``, ``name``, ``state``, ``runs_on``, and what
    it posts with: ``show_op``, ``said_ids``, ``tell_said``); ``caller`` is
    who a request was authorized as (``kind``, ``uid``, ``name``, ``handle``).
    """

    #: The key of a ui socket op's body holding a message said in a session.
    said_key: str
    #: The AG-UI custom event that says which turn a stream is.
    turn_event: str
    #: What the session's listener raises when it is refused.
    listen_refused: Type[BaseException]
    #: The turns run once each.
    turns: Turns

    # --- what every part reads ------------------------------------------------------------

    def redact(self, text: str) -> str:
        """Say a text, every credential in it withheld."""
        ...

    def new_id(self) -> str:
        """Make the id of a message."""
        ...

    # --- the poster ------------------------------------------------------------------------

    def runs_mentions(self, caller: Any) -> bool:
        """Whether what this caller posts runs the agents it names: a person only."""
        ...

    def bearer_of(self, caller: Any) -> str:
        """Say the poster's own token, as their request carried it; ``""`` for nobody's."""
        ...

    # --- the session -----------------------------------------------------------------------

    def context_of(self, live: Any) -> List[Mapping[str, Any]]:
        """Say the session's latest messages, ``{role, content, author}``, oldest first, bounded."""
        ...

    def posting_as(self, author: Mapping[str, Any]) -> ContextManager[None]:
        """Stamp what is kept inside the block with ``author``."""
        ...

    def tell_working(
        self, live: Any, working: Optional[AgentWorking], *, uid: str = ""
    ) -> None:
        """Tell the session an agent is at work on a mention; ``None`` with its ``uid`` ends it."""
        ...

    def listen(
        self, base: str, token: str, session_uid: str, **how: Any
    ) -> AsyncIterator[Mapping[str, Any]]:
        """Read a session's ui socket from a terminal: each op's body as it comes.

        ``how`` says the reader's ``channel``, a ``connect`` standing in for
        the socket's, and ``opened``: awaited once per connection, as soon
        as it is welcomed, with ``send(text)``, which writes one frame on
        that connection (a bridge's waits, `contract.wait_frame`); and
        ``prove``, an attached agent's: the listener asks the runtime for
        the connection's nonce first, and says hello with what
        ``prove(nonce)`` answers (its token and a proof over that nonce,
        `presented.joined`) in place of ``token``.
        """
        ...

    # --- the agents of this runtime never deployed -------------------------------------

    def agents_here(
        self, live: Any, caller: Any, listed: Set[str]
    ) -> List[Mentionable]:
        """Say the runtime's own agents its owner may mention, none of ``listed``; in memory."""
        ...

    def is_served_here(self, agent_uid: str) -> bool:
        """Whether a mention of this agent runs its turn on this runtime."""
        ...

    def one_here(
        self,
        live: Any,
        mentioned: Mentionable,
        text: str,
        caller: Any,
        message_uid: str,
        bearer: str,
        asked_in: Any = None,
    ) -> Awaitable[None]:
        """Run the turn of an agent of this runtime and post its answer, or say why not."""
        ...

    # --- the agents attached to a session -----------------------------------------

    def attached_mentionables(self, live: Any) -> List[Mentionable]:
        """Say the attached agents present in the session (`safeguards.Safeguard.present`); in memory."""
        ...

    def attached_present(self, live: Any) -> Set[str]:
        """Say the uids (upper case) of the attached agents present in the session."""
        ...

    def offline_mentions(self, live: Any) -> Set[str]:
        """Say the names the session's attached agents that are away are known by."""
        ...

    def deliver_attached(self, live: Any, mention: AttachedMention) -> bool:
        """Hand a mention to an attached agent; ``False`` when it is away or cannot take it."""
        ...

    # --- a mention sent over A2A ---------------------------------------------------------

    def card_app(self, agent_uid: str) -> Any:
        """Say the agent as its card names it (``name``, ``description``, ``version``, ``tags``)."""
        ...

    def session_keys_url(self) -> str:
        """Say where ai-agents publishes its session public keys: its base
        URL followed by `tokens.KEYS_PATH`; ``""`` when this runtime was not told."""
        ...

    def runs_agent(self, agent_uid: str) -> bool:
        """Whether this runtime is the deployment of this agent: a mention
        token for any other agent is refused here."""
        ...

    def mention_turn(
        self,
        agent_uid: str,
        request: Any,
        mention: MentionToken,
        said: MentionMetadata,
        text: str,
        context_id: str,
        event_id: str,
    ) -> Awaitable[Any]:
        """Run the mention's turn for its poster: the turn's AG-UI stream, or the HTTP refusal.

        ``mention`` is the verified mention token, and the one thing that
        says who the poster is (``mention.poster``): the session is opened
        for them from it. ``request`` carries no sign-in of theirs and is
        never authorized as a person.
        """
        ...


_HOST: List[Host] = []


def serve(host: Optional[Host]) -> None:
    """
    Say the host of this process; ``None`` takes it back.

    Parameters
    ----------
    host : Host or None
        What holds the sessions.
    """
    _HOST.clear()
    if host is not None:
        _HOST.append(host)


def session_keys_url() -> str:
    """
    Say where ai-agents publishes its session public keys, as the host knows it.

    Returns
    -------
    str
        The JWKS document's URL.

    Raises
    ------
    NoSessionKeys
        When the host was not told: no mention token is read, so none is taken.
    NotHosted
        When no runtime holds the sessions.
    """
    url = str(host().session_keys_url() or "").strip()
    if not url:
        raise NoSessionKeys(
            "This runtime was not told where ai-agents publishes its session keys "
            f"(its URL followed by {KEYS_PATH}): no mention is taken."
        )
    return url


def forget() -> None:
    """Forget the host (a test): the next call finds it again."""
    _HOST.clear()


def host() -> Host:
    """
    Say what holds the sessions, found once per process.

    Returns
    -------
    Host
        The one `serve` said, else the one a runtime declares in `HOST_GROUP`.

    Raises
    ------
    NotHosted
        When none is said and no installed runtime declares one, or several do.
    """
    if _HOST:
        return _HOST[0]
    from importlib.metadata import entry_points

    declared = list(entry_points(group=HOST_GROUP))
    if len(declared) != 1:
        raise NotHosted(
            "Mentions run where sessions are held: "
            + (
                "no runtime is installed that holds them (`pip install agent-runtimes`)."
                if not declared
                else "several runtimes say they hold them ("
                + ", ".join(sorted(point.value for point in declared))
                + "): keep one."
            )
        )
    found: Host = declared[0].load()()
    _HOST.append(found)
    return found
