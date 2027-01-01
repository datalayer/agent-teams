# Copyright (c) 2025-2026 Datalayer, Inc.
#
# BSD 3-Clause License

"""Session mode: one shared session, read whole by every member.

In session mode no member keeps a conversation of its own for the session.
Its history is one record held by the server that serves the team tools: it
belongs to no agent, every member is equal before it, and it outlives any
member that stops. This module is the logic of that record and holds none
of it: what a turn is, who may be a member, who answers and in which order,
what a member reads, and when the past is read as one summary.

**What is shared** (`Turn`): people's messages, agents' answers, and one
line per tool an agent called, the tool and its outcome (`ToolLine`). Never
the inputs or the outputs of a tool call, an agent's files, its memory or
its reasoning: a turn has no field for them, and a field it does not have
is refused.

**Who may be a member** (`may_join`): an agent run as the account the
session is run as, or the native agent of a person who writes in the
session, let in by an invite. Any other is refused in a sentence that names
team mode: a conversation never crosses accounts, a message's text may.

**An invite lets a native agent in, in both modes** (`admitted`). A sign-in
says who a native agent, an assistant or a local agent works for; it lets
the agent into no session. Such an agent is a member only by an invite made
by whoever may share the session, for that one session, one sponsor and one
client, checked at each call: revoked, ended or past its end, or its
sponsor writing in the session no more, the agent is refused at once. In
session mode the invite is the owner's consent that the agent reads the
whole session and sends it to its sponsor's model provider.

**One turn at a time** (`turn_order`): the agents a message names run in
the order named, each after the answer before it was written. A message
that names nobody is answered by the session's first member, the agent it
was created with; when that agent is not running the person is told to
name one.

**What a member reads** (`read_from`): everything since its last turn, the
whole the first time. The server keeps one cursor per member, moved when
the member writes its turn, so a read is one bounded range, never a scan.

**A history too long for a model** (`summary_due`, `fold`): once what is
not summarised passes `SHARED_CONTEXT_TOKENS`, what came before the recent
messages is written as one summary, once, and every member reads the same
one: one version of the past, paid for once. The summariser is given
(`Summarise`): no model is called here. Sizes are counted when a turn is
written (`approx_tokens`), so nothing is measured at a read.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import (
    Any,
    Awaitable,
    Callable,
    Dict,
    List,
    Literal,
    Mapping,
    NamedTuple,
    Optional,
    Protocol,
    Sequence,
    Tuple,
    TypeVar,
)

from pydantic import BaseModel, ConfigDict, Field, model_validator

from .chain import ALLOWED, Decision, refused
from .contract import (
    AGENT,
    MAX_MENTIONS,
    MAX_POST_CHARS,
    CHARS_PER_TOKEN,
    SHARED_CONTEXT_TOKENS,
    SHARED_RECENT_MESSAGES,
    same_account,
)

__all__ = [
    "FIRST_MEMBER_AWAY",
    "INVITE_ENDED",
    "NOT_A_MEMBER",
    "NOT_INVITED",
    "SPONSOR_WRITES_NO_MORE",
    "SUMMARY_CHARS",
    "TOOL_LINES",
    "TOOL_OUTCOMES",
    "History",
    "Order",
    "Summarise",
    "Summary",
    "ToolLine",
    "ToolOutcome",
    "Turn",
    "admitted",
    "agent_turn",
    "approx_tokens",
    "fold",
    "may_join",
    "person_turn",
    "read_from",
    "summary_due",
    "to_fold",
    "turn_order",
]

#: How a tool call ended, as a line of the history says it.
ToolOutcome = Literal["done", "failed", "refused"]
TOOL_OUTCOMES: Tuple[str, ...] = ("done", "failed", "refused")

#: The tool lines one turn holds at most.
TOOL_LINES = 50

#: The longest shared summary, in characters.
SUMMARY_CHARS = 16000

#: The turns one fold reads at most: a summary late by more is caught up in several.
_FOLD_ROWS = 500

#: What a tool's name holds: no space, so no input rides in it.
_TOOL = r"^[A-Za-z0-9_.:/\-]{1,128}$"

#: What a turn weighs beside its text, and each of its tool lines, in tokens.
_TURN_TOKENS = 16
_LINE_TOKENS = 8

#: Said of an agent that may not be a member of a session in session mode.
NOT_A_MEMBER = (
    "@{name} is run as another account than this session ({account}). A session in "
    "session mode is read whole by its members, so it takes only agents run as its "
    "own account and the native agents of people who write in it. Use a session in "
    "team mode: there a message's text crosses accounts, and nothing more."
)

#: Said to a native agent, an assistant or a local agent that no invite lets into a session.
NOT_INVITED = (
    "A sign-in alone lets no agent into a session: ask whoever may share this one "
    "to invite you (agent sessions invite <address> --client {client})."
)

#: Said to one whose invite was revoked, ended with its session, or is past its end.
INVITE_ENDED = (
    "Your invite into this session stands no more: ask whoever may share the session for a new one."
)

#: Said to one whose sponsor may not write in the session any more.
SPONSOR_WRITES_NO_MORE = (
    "Your sponsor does not write in this session any more: you are no member of it."
)

#: Said to a person whose message names nobody while the first member is not running.
FIRST_MEMBER_AWAY = (
    "The agent this session was created with is not running: name the agent that "
    "should answer (@name)."
)


def approx_tokens(text: str) -> int:
    """
    Estimate the tokens of a text, with no tokenizer: `CHARS_PER_TOKEN` characters a token.

    Parameters
    ----------
    text : str
        The text.

    Returns
    -------
    int
        Its length over `CHARS_PER_TOKEN`, rounded up.
    """
    return (len(text) + CHARS_PER_TOKEN - 1) // CHARS_PER_TOKEN


class ToolLine(BaseModel):
    """
    One tool an agent called in its turn: the tool and its outcome, nothing more.

    Attributes
    ----------
    tool : str
        The tool's name: letters, digits and ``_ . : / -``, no space.
    outcome : str
        How the call ended: ``done``, ``failed`` or ``refused``.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    tool: str = Field(pattern=_TOOL)
    outcome: ToolOutcome

    def said(self) -> str:
        """
        Say the line as a member reads it.

        Returns
        -------
        str
            ``"search (done)"``.
        """
        return f"{self.tool} ({self.outcome})"


class Turn(BaseModel):
    """
    One turn of a shared session: a person's message, or an agent's answer.

    Attributes
    ----------
    seq : int
        Its place in the history, given by the store: 1 for the first turn.
    message_id : str
        The id of the message in the session.
    author : dict
        Who wrote it, as the server stamped it: a person, or an agent
        (`contract.AgentAuthor`).
    text : str
        What it says, at most `MAX_POST_CHARS`.
    tools : tuple of ToolLine
        One line per tool an agent called; a person's turn holds none.
    reply_to : str
        The id of the message an agent's turn answers, ``""`` for a person's.
    tokens : int
        What it weighs (`approx_tokens`), counted once, when it is written.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    seq: int = Field(default=0, ge=0)
    message_id: str = Field(min_length=1, max_length=64)
    author: Dict[str, Any]
    text: str = Field(max_length=MAX_POST_CHARS)
    tools: Tuple[ToolLine, ...] = Field(default=(), max_length=TOOL_LINES)
    reply_to: str = ""
    tokens: int = Field(default=0, ge=0)

    @model_validator(mode="after")
    def _only_an_agent_calls_tools(self) -> "Turn":
        """Hold that a person's turn says no tool."""
        if self.tools and self.author.get("kind") != AGENT:
            raise ValueError("Only an agent's turn says the tools it called.")
        return self


def _weighed(text: str, tools: Sequence[ToolLine]) -> int:
    """What a turn weighs, in tokens."""
    return approx_tokens(text) + _TURN_TOKENS + _LINE_TOKENS * len(tools)


def person_turn(author: Mapping[str, Any], text: str, message_id: str) -> Turn:
    """
    Make the turn a person's message is in a shared session.

    Parameters
    ----------
    author : Mapping
        The person, as the server stamped them (``kind``, ``uid``, ``name``).
    text : str
        What they wrote.
    message_id : str
        The id of their message in the session.

    Returns
    -------
    Turn
        The turn, weighed; the store gives its place.
    """
    return Turn(message_id=message_id, author=dict(author), text=text, tokens=_weighed(text, ()))


def agent_turn(
    author: Mapping[str, Any],
    text: str,
    tools: Sequence[ToolLine],
    message_id: str,
    reply_to: str,
) -> Turn:
    """
    Make the turn an agent's answer is in a shared session.

    Parameters
    ----------
    author : Mapping
        The agent, as the server stamped it (`contract.AgentAuthor`).
    text : str
        Its answer.
    tools : sequence of ToolLine
        One line per tool it called.
    message_id : str
        The id of its answer in the session.
    reply_to : str
        The id of the message it answers.

    Returns
    -------
    Turn
        The turn, weighed; the store gives its place.
    """
    return Turn(
        message_id=message_id,
        author=dict(author),
        text=text,
        tools=tuple(tools),
        reply_to=reply_to,
        tokens=_weighed(text, tools),
    )


class Summary(BaseModel):
    """
    The one shared summary of a session's past.

    Attributes
    ----------
    upto : int
        The place of the last turn it covers: the turns after it are read in full.
    text : str
        The summary, at most `SUMMARY_CHARS`.
    tokens : int
        What it weighs (`approx_tokens`).
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    upto: int = Field(ge=1)
    text: str = Field(min_length=1, max_length=SUMMARY_CHARS)
    tokens: int = Field(ge=0)


def admitted(
    invite: Optional[Mapping[str, Any]],
    *,
    session: str,
    sponsor_uid: str,
    client: str,
    now: float,
    sponsor_writes: bool,
    signed_in: bool = False,
) -> Decision:
    """
    Decide whether a native agent, an assistant or a local agent is let into a session.

    Asked at each call, in both modes, of what the server holds: nothing is read.

    Parameters
    ----------
    invite : SessionInvite or None
        The invite the server holds for the agent, ``None`` for none.
    session : str
        The session of the call, ``<AGENT_ULID>:<SESSION_ULID>``.
    sponsor_uid : str
        The person the agent's token names.
    client : str
        The agent's client.
    now : float
        The time, in seconds since the epoch.
    sponsor_writes : bool
        Whether the sponsor may write in the session now.
    signed_in : bool
        Whether the sponsor signed this client in themselves, in their
        browser (OAuth), as the server read it in the token it verified:
        never what the caller says. That sign-in is their approval. Any
        other caller (a machine key's, the default) needs an invite its
        sponsor approved for its key.

    Returns
    -------
    Decision
        Allowed for an invite of that session, that sponsor and that
        client, approved unless ``signed_in``, not revoked, not ended and
        not past its end, while its sponsor writes in the session; a
        sentence otherwise.
    """
    if (
        invite is None
        or str(invite.get("session") or "").upper() != session.upper()
        or str((invite.get("sponsor") or {}).get("uid") or "") != sponsor_uid
        or invite.get("client") != client
        or not (signed_in or invite.get("approved"))
    ):
        return refused(NOT_INVITED.format(client=client or "<client>"), "not_invited")
    if invite.get("revoked") or invite.get("ended"):
        return refused(INVITE_ENDED, "not_invited")
    try:
        expires = datetime.fromisoformat(str(invite.get("expires") or "").replace("Z", "+00:00"))
    except ValueError:
        return refused(INVITE_ENDED, "not_invited")
    if expires.tzinfo is None:
        expires = expires.replace(tzinfo=timezone.utc)
    if now >= expires.timestamp():
        return refused(INVITE_ENDED, "not_invited")
    if not sponsor_writes:
        return refused(SPONSOR_WRITES_NO_MORE, "not_invited")
    return ALLOWED


def may_join(
    session: Mapping[str, Any],
    agent: Mapping[str, Any],
    *,
    name: str = "",
    invited: bool = False,
) -> Decision:
    """
    Decide whether an agent may be a member of a session in session mode.

    Parameters
    ----------
    session : RunsAs
        The account the session is run as.
    agent : RunsAs
        The account the agent is run as.
    name : str
        How the agent is typed, for the sentence.
    invited : bool
        For a native agent: whether an invite lets it in (`admitted`), which
        holds only while its sponsor writes in the session.

    Returns
    -------
    Decision
        Allowed for an agent run as the session's account, or the invited
        native agent of a person who writes in the session; any other is
        refused in a sentence that names team mode.
    """
    if invited or same_account(session, agent):
        return ALLOWED
    return refused(
        NOT_A_MEMBER.format(
            name=str(name).lstrip("@") or "that agent",
            account=str(session.get("handle") or "its account"),
        ),
        "not_a_member",
    )


M = TypeVar("M")


class Order(NamedTuple):
    """Who answers a person's message in a shared session, one after the other."""

    #: The members to run, in order: each after the answer before it was written.
    members: Tuple[Any, ...]
    #: What the person is told when nobody runs; ``""`` otherwise.
    sentence: str = ""


def turn_order(named: Sequence[M], first: Optional[M], *, first_running: bool) -> Order:
    """
    Say who answers a person's message in a shared session, and in which order.

    Parameters
    ----------
    named : sequence of members
        The members the message names, in the order it names them.
    first : member or None
        The session's first member: the agent it was created with.
    first_running : bool
        Whether that agent is running now, as the server holds it.

    Returns
    -------
    Order
        The members named, each once, `MAX_MENTIONS` at most; for a message
        that names nobody the first member, or, when it is not running, the
        sentence that tells the person to name one.
    """
    if named:
        order: List[M] = []
        for member in named:
            if member not in order:
                order.append(member)
                if len(order) == MAX_MENTIONS:
                    break
        return Order(tuple(order))
    if first is None or not first_running:
        return Order((), FIRST_MEMBER_AWAY)
    return Order((first,))


def read_from(cursor: int, summary: Optional[Summary]) -> Tuple[int, bool]:
    """
    Say where a member's read of a shared session starts.

    Parameters
    ----------
    cursor : int
        The place of the member's last turn; 0 for a member that wrote none.
    summary : Summary or None
        The shared summary, when the history has one.

    Returns
    -------
    tuple of (int, bool)
        The place after which the turns are read in full, and whether the
        summary is read before them: it is when the member's last turn is
        inside what the summary covers.
    """
    if summary is not None and cursor < summary.upto:
        return summary.upto, True
    return cursor, False


def summary_due(tail_tokens: int) -> bool:
    """
    Say whether a history is to be summarised.

    Parameters
    ----------
    tail_tokens : int
        What the turns after the summary weigh, as the store counted them.

    Returns
    -------
    bool
        True past `SHARED_CONTEXT_TOKENS`.
    """
    return tail_tokens > SHARED_CONTEXT_TOKENS


def to_fold(tail: Sequence[Turn]) -> List[Turn]:
    """
    Say the turns a new summary takes in: all but the recent ones.

    Parameters
    ----------
    tail : sequence of Turn
        The turns after the summary, oldest first.

    Returns
    -------
    list of Turn
        Those before the last `SHARED_RECENT_MESSAGES`, which stay read in full.
    """
    return list(tail[: max(0, len(tail) - SHARED_RECENT_MESSAGES)])


#: ``(the session, the summary so far, the turns to take in) -> the new
#: summary's text``: given by the server, which pays for it once, on the
#: account the session is run as. It is told the session's address: a
#: summary is written beside the call that made it due, and for no caller.
Summarise = Callable[[str, Optional[Summary], Sequence[Turn]], Awaitable[str]]


class History(Protocol):
    """What `fold` asks of the store that holds a shared session's history."""

    def summary(self, address: str) -> Awaitable[Optional[Summary]]:
        """Say the shared summary, ``None`` for a history with none."""
        ...

    def turns_after(self, address: str, seq: int, limit: int) -> Awaitable[List[Turn]]:
        """Say the turns after a place, oldest first, ``limit`` at most."""
        ...

    def set_summary(
        self, address: str, summary: Summary, *, was: int, folded_tokens: int
    ) -> Awaitable[bool]:
        """Write the summary when the one held still covers up to ``was``; else ``False``."""
        ...


async def fold(history: History, address: str, summarise: Summarise) -> Optional[Summary]:
    """
    Write the shared summary of a history that passed its bound, once.

    Called by the server after a turn is written, beside it: the writer
    waits for nothing. Two folds at once write one summary: the second finds
    the one held changed, and writes nothing.

    Parameters
    ----------
    history : History
        The store that holds the history.
    address : str
        The session.
    summarise : Summarise
        What writes a summary's text, told the session it is for.

    Returns
    -------
    Summary or None
        The summary written; ``None`` when the history is within its bound,
        or when another fold wrote one meanwhile.
    """
    held = await history.summary(address)
    was = held.upto if held is not None else 0
    tail = await history.turns_after(address, was, _FOLD_ROWS)
    # Asked again of what was read: a fold that came after another finds nothing due.
    if not summary_due(sum(turn.tokens for turn in tail)):
        return None
    taken = to_fold(tail)
    if not taken:
        return None
    text = (await summarise(address, held, taken)).strip()[:SUMMARY_CHARS]
    if not text:
        return None
    written = Summary(upto=taken[-1].seq, text=text, tokens=approx_tokens(text))
    kept = await history.set_summary(
        address, written, was=was, folded_tokens=sum(turn.tokens for turn in taken)
    )
    return written if kept else None
