# Copyright (c) 2025-2026 Datalayer, Inc.
#
# BSD 3-Clause License

"""What the parts of a team in one session say to each other: kinds, limits, shapes, signatures.

An agent takes part in another agent's session as an author of kind `AGENT`:
a person's message naming ``@researcher`` runs a turn of that agent in a
session of its own, opened for the poster, and its answer is posted back into
the session it was named in, stamped with an `AgentAuthor`. Everybody in
the session reads it on the ui socket as any message (the ``meta`` op
``{said, by}``), and sees the agent at work meanwhile (``{agent_working}``).

This module holds no logic beyond pure builders: every part of the feature
imports it, and it changes only as a whole.

- the kinds and the extension's URI (`AGENT`, `EXTENSION_URI`);
- the limits (`MAX_MENTIONS`, `MAX_HOPS`, `MAX_POST_CHARS`,
  `CONTEXT_MESSAGES`, `CONTEXT_CHARS`, `MENTIONABLE_ROWS`);
- the shapes (`RunsAs`, `AgentAuthor`, `Mentionable`, `AgentPost`,
  `AgentWorking`);
- the builders (`agent_author`, `agent_said_by`);
- the signatures one part provides another (`MentionableFor`,
  `RelayMentions`, `TellWorking`);
- the route (`MENTIONABLE_PATH`), the ui socket's op (`WORKING_OP`), the key
  naming the one reader a frame is told to (`ONLY_FOR`, `reader_key`,
  `only_for_of`) and the kind of a session a mention opened (`RELAYED`).

The identifiers said on the wire (`EXTENSION_URI`, `MENTION_OP`,
`TURN_KEY`, `LATE_KEY`) are said here once: ai-agents, the web page and
every bridge say the same.

**Over A2A.** ai-agents hands a mention to the agent it names over A2A, for
its poster (`agent_teams.mentions.a2a`): ``message/send`` or
``message/stream`` at `A2A_PATH` on the agent's runtime, with a mention
token ai-agents signs for that one mention (`agent_teams.mentions.tokens`:
never the poster's own sign-in), the extension activated in the
`EXTENSIONS_HEADER` header (and the message's ``extensions``), and the mention said in the
message's ``metadata`` under `EXTENSION_URI` (`MentionMetadata`). The
message's ``contextId``, when given, is the session the agent last answered
that poster in, from the same session S: the turn continues it. The answer
is the task's artifact; the task's ``contextId`` is the agent's session.
Its card at `CARD_PATH` declares the extension (`mention_extension`).

- the route and the header (`A2A_PATH`, `CARD_PATH`, `EXTENSIONS_HEADER`);
- the shape (`MentionMetadata`) and the card's extension (`mention_extension`).

**Attached agents.** A person's own agent (Claude Code, Codex,
Copilot) is an Agent of its sponsor (*Ann's Claude Code*), listed with their
agents and reused across sessions. It runs on the sponsor's machine and joins
a session by invite, as a collaborator does: the invite's code, redeemed with
the sponsor's own credential, gives a short-lived token of kind `ATTACHED`
that names one agent and one session, renewed with the sponsor's credential
while the invite stands. It reads the whole session, and a mention reaches it
as the ui socket's ``meta`` op `MENTION_OP` (`AttachedMention`), told on
the session's ui socket to that agent's own connections alone (its body's
``only_for`` names it, as a refusal names its poster): the op's ``to`` names
the agent it is for, and a bridge that reconnects reads it again from its
cursor. It never
carries the session's messages: the agent reads them itself, so the op holds
the mention quoted under its provenance and nothing more. Its posts are
stamped with an `AgentAuthor` carrying
its `client` and `sponsor`, and trigger nothing: it never mentions, approves
or shares. Its inference is on its sponsor's own plan.

- the kinds (`ATTACHED`, `Reach`, `Client`), the limits and deadlines
  (`MENTION_DEADLINE_S`, `QUEUED_MENTIONS`, `ATTACHED_PROGRESS_POSTS`,
  `ATTACHED_POSTS_PER_MINUTE`, `ATTACHED_POSTS_PER_HOUR`, `ATTACHED_PRESENT_S`,
  `READ_ROWS`, `INVITE_HOURS`, `INVITE_MAX_HOURS`, `ATTACH_REQUEST_S`,
  `ATTACHED_TOKEN_S`), held to by `mentions.safeguards`;
- the shapes (`Sponsor`, `AttachedMention`, `SessionInvite`,
  `AttachedGrant`) and the builder `attached_author`;
- the signature the relay calls (`DeliverAttached`) and the op (`MENTION_OP`).
"""

from __future__ import annotations

import json
import re
from typing import (
    Any,
    Awaitable,
    List,
    Literal,
    Mapping,
    Optional,
    Protocol,
)

from pydantic import BaseModel, ConfigDict, Field, field_validator

# Pydantic reads these TypedDicts on Python < 3.12 from typing_extensions only.
from typing_extensions import NotRequired, TypedDict

__all__ = [
    "FOR_AGENTS_KEY",
    "FOR_OTHERS_EVENT",
    "A2A_PATH",
    "CARD_PATH",
    "EXTENSIONS_HEADER",
    "MentionMetadata",
    "mention_extension",
    "AGENT",
    "LATE_KEY",
    "ONLY_FOR",
    "RELAYED",
    "TURN_KEY",
    "only_for_of",
    "reader_key",
    "turn_key",
    "ATTACHED",
    "ATTACHED_POSTS_PER_HOUR",
    "ATTACHED_POSTS_PER_MINUTE",
    "ATTACHED_PRESENT_S",
    "ATTACHED_PROGRESS_POSTS",
    "ATTACHED_TOKEN_S",
    "ATTACHED_WAITS",
    "CLIENTS",
    "ATTACH_REQUEST_S",
    "INVITE_HOURS",
    "INVITE_MAX_HOURS",
    "MENTION_DEADLINE_S",
    "MENTION_OP",
    "MESSAGE_ID",
    "QUEUED_MENTIONS",
    "READ_ROWS",
    "REACHES",
    "SOCKET_WAITS",
    "WAIT_FRAME",
    "AttachedGrant",
    "AttachedMention",
    "Client",
    "DeliverAttached",
    "Reach",
    "SessionInvite",
    "Sponsor",
    "attached_author",
    "wait_frame",
    "waits_of",
    "CONTEXT_CHARS",
    "CONTEXT_MESSAGES",
    "EXTENSION_URI",
    "MAX_HOPS",
    "MAX_MENTIONS",
    "MAX_POST_CHARS",
    "MENTIONABLE_PATH",
    "MENTIONABLE_ROWS",
    "WORKING_OP",
    "AgentAuthor",
    "AgentPost",
    "AgentWorking",
    "Mentionable",
    "MentionableFor",
    "RelayMentions",
    "RunsAs",
    "TellWorking",
    "agent_author",
    "agent_said_by",
]

#: The kind of an author, and of a caller, that is an agent in another's session.
AGENT = "agent"

#: The A2A extension an agent speaks to post into a session of another runtime,
#: as ai-agents activates it.
EXTENSION_URI = "https://datalayer.ai/extensions/agent-teams/v1"

#: What leads the id of a mention's turn, one per (session, message, agent).
TURN_KEY = "team"

#: What leads the id of the notice told when an attached agent answers a
#: mention past its deadline: ``<LATE_KEY>-<mention uid>-<agent uid>``.
LATE_KEY = "team-late"

#: The kind of ``runs_on`` of a session a mention opened: no mention relays from it.
RELAYED = "session"

#: The AG-UI custom event a run says when its person's message is for other
#: agents alone (`relay.addressed`): the session's own agent was not run, the
#: run holds no answer, and the agents named post theirs. Its value is
#: ``{"message_id": <the message's id in the session>}``.
FOR_OTHERS_EVENT = "team.for_others"

#: The key of a kept message's metadata naming the agents it is for, when it
#: is a person's for other agents alone: kept quoted, as the session's own
#: agent's model reads it (`envelope.quoted_post`); people read it with its
#: quote taken away.
FOR_AGENTS_KEY = "for_agents"

#: The key of a ``said`` op's body naming the one reader it is told to
#: (`reader_key`): the ui socket delivers it to nobody else.
ONLY_FOR = "only_for"

#: The agents one message names at most; more are not run.
MAX_MENTIONS = 3
#: Only a person's mention runs an agent: an agent's answer names nobody it runs.
MAX_HOPS = 0
#: The longest text an agent posts, or is sent, in one message.
MAX_POST_CHARS = 8000
#: The messages of the session sent with a mention to an agent that runs as
#: the same account; an agent of another account gets the mention's text only.
CONTEXT_MESSAGES = 10
#: The longest context sent with a mention, all messages together.
CONTEXT_CHARS = 16000
#: The agents the mentionable route answers at most.
MENTIONABLE_ROWS = 50

#: The route of the agents a poster may mention in a session, under the API prefix.
MENTIONABLE_PATH = "/agents/{agent_uid}/sessions/{session_uid}/mentionable"
#: The key of the ui socket's ``meta`` op telling an agent at work in a session.
WORKING_OP = "agent_working"

#: Where an agent is sent a mention over A2A, under the API prefix: JSON-RPC
#: ``message/send`` and ``message/stream``.
A2A_PATH = "/agents/{agent_uid}/a2a/"
#: Where its A2A card is read, under the API prefix.
CARD_PATH = "/agents/{agent_uid}/a2a/.well-known/agent-card.json"
#: The header an A2A client activates extensions in, and the agent answers which in.
EXTENSIONS_HEADER = "A2A-Extensions"

#: The kind of a caller that is an attached agent: a person's own agent,
#: run on their machine, in one session it was invited to.
ATTACHED = "attached"

#: How a mentioned agent is reached: run in this runtime, called over A2A, or
#: told the mention on the session's ui socket, which it reads (attached).
Reach = Literal["runtime", "a2a", "attached"]
REACHES: tuple[str, ...] = ("runtime", "a2a", "attached")

#: The agent an attached agent is: a native agent (Claude Code, Codex,
#: Copilot), a local Datalayer agent its sponsor's machine runs (``datalayer``,
#: or ``agentcore`` when it is run behind AgentCore's contract), or another.
Client = Literal["claude-code", "codex", "copilot", "datalayer", "agentcore", "other"]
CLIENTS: tuple[str, ...] = (
    "claude-code",
    "codex",
    "copilot",
    "datalayer",
    "agentcore",
    "other",
)

#: The ui socket's ``meta`` op that hands a mention to an attached agent, as
#: every bridge reads it.
MENTION_OP = "team_mention"
#: How long a mentioned attached agent has to answer before its working line ends.
MENTION_DEADLINE_S = 600
#: The mentions waiting for one attached agent behind the one it works on;
#: more are refused in a sentence.
QUEUED_MENTIONS = 3
#: The progress posts an attached agent makes on one mention, beside its one answer.
ATTACHED_PROGRESS_POSTS = 3
#: The posts an attached agent makes in a session per minute at most.
ATTACHED_POSTS_PER_MINUTE = 10
#: The posts an attached agent makes in a session per hour at most.
ATTACHED_POSTS_PER_HOUR = 60
#: How long an attached agent stays present after its last wait closed, in seconds.
ATTACHED_PRESENT_S = 60
#: The frame an attached agent's bridge tells the runtime its open waits
#: with, on the session's ui socket it holds already: ``{"t": "wait", "open": n}``.
WAIT_FRAME = "wait"
#: The waits one socket of an attached agent says open at most.
ATTACHED_WAITS = 8
#: The clients whose socket is itself a wait: Claude Code, loaded as a
#: channel, is pushed each mention and calls no wait.
SOCKET_WAITS: tuple[str, ...] = ("claude-code",)
#: The messages one read of the session answers an attached agent at most.
READ_ROWS = 50
#: How long an invite stands by default, and at most.
INVITE_HOURS = 8
INVITE_MAX_HOURS = 168
#: How long a machine's request to join waits for its sponsor's approval.
ATTACH_REQUEST_S = 600
#: How long an attached agent's token lasts; its machine's key renews it.
ATTACHED_TOKEN_S = 300

_ULID_CHARS = 26

#: What a session's message id is: as the session keeps it (a uuid4's hex
#: today), never a ULID.
MESSAGE_ID = r"[0-9A-Za-z_-]{1,64}"
_MESSAGE_ID = re.compile(MESSAGE_ID)


class RunsAs(TypedDict):
    """The account an agent runs as: its policy and its bill."""

    kind: Literal["user", "team", "organization"]
    handle: str


class Sponsor(TypedDict):
    """The person an attached agent is the agent of, on whose plan it runs."""

    uid: str
    name: str


class AgentAuthor(TypedDict):
    """An agent as the author of a message, stamped as ``metadata["author"]``.

    An attached agent's author also carries its `client` and its `sponsor`,
    and its `session` is the session it posted in.
    """

    kind: Literal["agent"]
    uid: str
    name: str
    handle: None
    emoji: str
    session: str
    runs_as: RunsAs
    client: NotRequired[Client]
    sponsor: NotRequired[Sponsor]


class Mentionable(TypedDict):
    """An agent a poster may mention in a session.

    `reach` says how the relay gets the mention to it; absent, ``"runtime"``.
    """

    agent_uid: str
    name: str
    mention: str
    emoji: str
    runs_as: RunsAs
    same_account: bool
    reach: NotRequired[Reach]


class AttachedMention(TypedDict):
    """A mention handed to an attached agent (the ``meta`` op `MENTION_OP`)."""

    #: The id of the message that named it (`MESSAGE_ID`); its answer replies to it.
    uid: str
    #: The attached agent's ULID.
    to: str
    #: The mention, quoted under its provenance header (``quoted_for_model``).
    text: str
    #: Who posted it, as the session shows them.
    by: str
    #: The session it was posted in, ``<AGENT_ULID>:<SESSION_ULID>``.
    session: str
    #: When the answer is due (ISO 8601, UTC).
    deadline: str


class SessionInvite(TypedDict):
    """An invite of a person's attached agent into a session, as ai-agents answers it."""

    uid: str
    #: The session, ``<AGENT_ULID>:<SESSION_ULID>``.
    session: str
    sponsor: Sponsor
    client: Client
    #: The attached agent it stands for, ``""`` until a machine is approved.
    agent_uid: str
    #: Whether its sponsor approved a machine's key for it.
    approved: bool
    #: That key, as its sponsor reads it: ``{fingerprint, label}``; empty until then.
    key: Mapping[str, str]
    invited_by_uid: str
    #: ISO 8601, UTC.
    expires: str
    revoked: bool
    #: Into a session that ended: it stands no more, whatever else it says.
    ended: bool


class AttachedGrant(TypedDict):
    """What a verified attached token says of its agent (`tokens.AttachedToken.grant`)."""

    agent_uid: str
    name: str
    emoji: str
    client: Client
    sponsor: Sponsor
    runs_as: RunsAs
    #: The one session it is in, ``<AGENT_ULID>:<SESSION_ULID>``.
    session: str
    invite_uid: str
    #: ISO 8601, UTC: when the invite ends.
    expires: str


class AgentWorking(TypedDict):
    """An agent at work on a mention in a session, since when."""

    uid: str
    name: str
    emoji: str
    session: str
    since: str


class AgentPost(BaseModel):
    """
    One mention, as it is relayed to the agent it names.

    Attributes
    ----------
    uid : str
        The id of the message that named the agent (`MESSAGE_ID`).
    from_address : str
        The session it was named in, ``<AGENT_ULID>:<SESSION_ULID>``.
    to_agent_uid : str
        The ULID of the agent named.
    text : str
        What the message said, at most `MAX_POST_CHARS`.
    refs : list of str
        The uids of the items it points at (documents, notebooks, …).
    hop : int
        How many mentions led here, at most `MAX_HOPS`.
    space_uid : str or None
        The Space the session is shared with, when it is.
    """

    model_config = ConfigDict(frozen=True)

    uid: str
    from_address: str
    to_agent_uid: str
    text: str = Field(max_length=MAX_POST_CHARS)
    refs: List[str] = Field(default_factory=list, max_length=20)
    hop: int = Field(default=0, ge=0, le=MAX_HOPS)
    space_uid: Optional[str] = None

    @field_validator("uid")
    @classmethod
    def _message_id(cls, value: str) -> str:
        """Hold a message's id, as the session keeps it."""
        value = value.strip()
        if not _MESSAGE_ID.fullmatch(value):
            raise ValueError(f"{value!r} is no message id.")
        return value

    @field_validator("to_agent_uid")
    @classmethod
    def _ulid(cls, value: str) -> str:
        """Hold a ULID, uppercased."""
        value = value.strip().upper()
        if len(value) != _ULID_CHARS:
            raise ValueError(f"{value!r} is no ULID.")
        return value

    @field_validator("from_address")
    @classmethod
    def _address(cls, value: str) -> str:
        """Hold a session's address, uppercased."""
        value = value.strip().upper()
        agent, _, session = value.partition(":")
        if len(agent) != _ULID_CHARS or len(session) != _ULID_CHARS:
            raise ValueError(f"{value!r} is no session address.")
        return value


class MentionMetadata(BaseModel):
    """
    A mention, as an A2A message says it: its ``metadata[EXTENSION_URI]``.

    Attributes
    ----------
    mentioned_in : str
        The session S it was posted in, ``<AGENT_ULID>:<SESSION_ULID>``.
    poster : str
        The uid of the person who posted it: the mention token's ``sub``.
    message_id : str
        The id of their message in S (`MESSAGE_ID`).
    runs_as : RunsAs
        The account the agent named runs as, as the poster was shown it.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    mentioned_in: str
    poster: str = Field(min_length=1, max_length=128)
    message_id: str
    runs_as: RunsAs

    @field_validator("mentioned_in")
    @classmethod
    def _address(cls, value: str) -> str:
        """Hold a session's address, uppercased."""
        return AgentPost._address(value)

    @field_validator("message_id")
    @classmethod
    def _message_id(cls, value: str) -> str:
        """Hold a message's id, as the session keeps it."""
        return AgentPost._message_id(value)


def mention_extension() -> dict[str, Any]:
    """
    Declare the extension, as an A2A card's ``capabilities.extensions`` lists it.

    Returns
    -------
    dict
        ``{uri, description, required, params}``: required, since the route
        answers mentions only; ``params`` names the metadata keys.
    """
    return {
        "uri": EXTENSION_URI,
        "description": (
            "A person's mention of this agent in another agent's session, "
            "run as that person in a session of its own; the answer is posted "
            "back in the session it was named in."
        ),
        "required": True,
        "params": {"metadata": sorted(MentionMetadata.model_fields)},
    }


def agent_author(
    agent_uid: str, name: str, emoji: str, session: str, runs_as: RunsAs
) -> AgentAuthor:
    """
    Build the author an agent's message is stamped with.

    Parameters
    ----------
    agent_uid : str
        The agent's ULID.
    name : str
        The agent's name, as people know it.
    emoji : str
        The agent's emoji, ``""`` for none.
    session : str
        The agent's own session the answer came from.
    runs_as : RunsAs
        The account the agent runs as.

    Returns
    -------
    AgentAuthor
        The author, its name and emoji trimmed.
    """
    return {
        "kind": "agent",
        "uid": agent_uid.strip().upper(),
        "name": " ".join(name.split())[:80] or agent_uid,
        "handle": None,
        "emoji": emoji.strip(),
        "session": session.strip().upper(),
        "runs_as": runs_as,
    }


def attached_author(grant: AttachedGrant) -> AgentAuthor:
    """
    Build the author an attached agent's post is stamped with.

    Parameters
    ----------
    grant : AttachedGrant
        What ai-agents said of its token.

    Returns
    -------
    AgentAuthor
        The author, in the session it posts in, with its client and sponsor.
    """
    author = agent_author(
        grant["agent_uid"],
        grant["name"],
        grant["emoji"],
        grant["session"],
        grant["runs_as"],
    )
    author["client"] = grant["client"]
    author["sponsor"] = {
        "uid": grant["sponsor"]["uid"],
        "name": " ".join(grant["sponsor"]["name"].split())[:80],
    }
    return author


def agent_said_by(author: Any) -> str:
    """
    Say how an agent's message is known: ``"Researcher (agent)"``.

    An attached agent's says its sponsor: ``"Claude Code (agent), with Ann"``.

    Parameters
    ----------
    author : Any
        A message's author.

    Returns
    -------
    str
        The words, ``""`` for an author that is no agent.
    """
    if not isinstance(author, Mapping) or author.get("kind") != AGENT:
        return ""
    said = f"{author.get('name') or author.get('uid') or 'An agent'} (agent)"
    sponsor = author.get("sponsor")
    if isinstance(sponsor, Mapping) and sponsor.get("name"):
        said += f", with {sponsor['name']}"
    return said


def turn_key(address: str, message_id: str, agent_uid: str) -> str:
    """
    Say the id of a mention's turn: one per (session, message, agent).

    Parameters
    ----------
    address : str
        The session the agent was named in.
    message_id : str
        The message naming it.
    agent_uid : str
        The agent named.

    Returns
    -------
    str
        ``<TURN_KEY>:<address>:<message id>:<agent uid>``.
    """
    return f"{TURN_KEY}:{address}:{message_id}:{agent_uid}"


def reader_key(caller: Any) -> str:
    """
    Say who reads on a ui socket, as a frame said only for them names them.

    Parameters
    ----------
    caller : Caller
        Who the socket's hello authenticated.

    Returns
    -------
    str
        ``<kind>:<uid>``.
    """
    return f"{getattr(caller, 'kind', '')}:{getattr(caller, 'uid', '')}"


def only_for_of(frame: str) -> str:
    """
    Say the one reader a ui socket frame is told to, ``""`` for everybody.

    Parameters
    ----------
    frame : str
        The frame, as the socket sends it.

    Returns
    -------
    str
        Its op's ``body[ONLY_FOR]``; ``""`` when it names nobody. A frame that
        names somebody but cannot be read names nobody who reads: ``"?"``.
    """
    try:
        said = json.loads(frame)
    except ValueError:
        return "?"
    op = said.get("op") if isinstance(said, dict) else None
    body = op.get("body") if isinstance(op, dict) else None
    named = body.get(ONLY_FOR) if isinstance(body, dict) else None
    return str(named) if named else ""


def wait_frame(waits: int) -> str:
    """
    Say the waits a bridge holds open, as the frame its socket sends.

    Parameters
    ----------
    waits : int
        How many are open now; more than `ATTACHED_WAITS` are said as that many.

    Returns
    -------
    str
        ``{"t":"wait","open":2}``.
    """
    return f'{{"t":"{WAIT_FRAME}","open":{max(0, min(int(waits), ATTACHED_WAITS))}}}'


#: What a wait frame holds: its type written out, or an escape (JSON lets
#: any character of a string be written ``\\uXXXX``). Asked before a frame
#: is parsed, so a frame with neither costs two searches and no parse.
_WAIT_MARK = f'"{WAIT_FRAME}"'
_ESCAPE = "\\"


def waits_of(frame: str) -> Optional[int]:
    """
    Read the waits a frame of an attached agent's socket says open.

    Parameters
    ----------
    frame : str
        A frame, as the socket received it.

    Returns
    -------
    int or None
        The waits open on that socket now; ``None`` for any other frame.

    Raises
    ------
    ValueError
        A wait frame that says no whole number from 0 to `ATTACHED_WAITS`.
    """
    if _WAIT_MARK not in frame and _ESCAPE not in frame:
        return None
    said = json.loads(frame)
    if not isinstance(said, dict) or said.get("t") != WAIT_FRAME:
        return None
    waits = said.get("open")
    if type(waits) is not int or not 0 <= waits <= ATTACHED_WAITS:
        raise ValueError(f"A wait frame says 0 to {ATTACHED_WAITS} waits open.")
    return waits


class MentionableFor(Protocol):
    """The agents a caller may mention in a held session (stream 2)."""

    def __call__(self, live: Any, caller: Any) -> Awaitable[List[Mentionable]]:
        """Answer them, at most `MENTIONABLE_ROWS`, in one bounded read."""
        ...


class RelayMentions(Protocol):
    """Relay the mentions of a person's message (stream 1); never blocks."""

    def __call__(self, live: Any, text: str, caller: Any, message_uid: str) -> None:
        """Schedule each mention's turn, and return at once."""
        ...


class TellWorking(Protocol):
    """Tell the session an agent is at work on a mention, or done (stream 2)."""

    def __call__(self, live: Any, working: Optional[AgentWorking], *, uid: str = "") -> None:
        """Send the ``agent_working`` op; ``None`` with the agent's ``uid`` ends it."""
        ...


class DeliverAttached(Protocol):
    """Hand a mention to an attached agent in a held session (the relay's ``attached`` branch)."""

    def __call__(self, live: Any, mention: AttachedMention) -> bool:
        """Send it on the agent's own connection, or queue it behind the one it works on.

        ``False`` when the agent is away or `QUEUED_MENTIONS` wait already:
        the relay then tells the poster in a sentence.
        """
        ...
