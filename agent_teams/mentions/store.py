# Copyright (c) 2025-2026 Datalayer, Inc.
#
# BSD 3-Clause License

"""What the team tools read and write: the records, and the three parts a server gives.

The team tools (`mentions.tools`) hold no state and speak no protocol. A
server that serves them gives three parts, and wires the tools to MCP:

- a **store** (`TeamStore`): the sessions and their members, the messages
  sent (`Request`), the counts of a chain and, in session mode, the history
  and its summary;
- a **deliverer** (`TeamDeliverer`): what starts a turn of a member that is
  called, shows an answer in the session, tells a refusal to its sender
  alone and publishes an event;
- a **presence** (`TeamPresence`): who is present and what each says it is
  doing, and the counts of posts and messages, all in memory.

**A message sent is one record** (`Request`): its id is the id under which
it is claimed, once per session, message and agent (`contract.turn_key`).
A task and a message to a member are that same record (`task_state`), so a
task survives a client that reconnects, and a message claimed again runs
one turn. A claim is a lease (`contract.CLAIM_LEASE_S`).

**Every read is bounded and keyed.** A member is read by its id, the
members of a session in one read of `MENTIONABLE_ROWS` at most, a message
by its id, the messages of a member and the turns of a history after a
cursor with a limit. A claim checks the queue, counts the chain's turn,
gives the turn its place in a shared session's order and writes the record
in one step. A wait is held open and answered the moment a message comes:
nothing polls. Presence is read from memory.

**A session and its members are read for the caller.** `TeamStore.session`,
`members` and `member` are given the `Caller` the server verified for the
call they are read in, so a store answers what that caller may see with
nothing kept beside the call; ``None`` when the platform itself acts (a
deadline, a lease's end, a wake-up that is due).

**A shared session has one turn at a time.** In session mode a session has
one place, held by the turn that runs: a message, a wake-up's turn and a
ready item's turn alike. A turn claimed while another holds the place waits
in line (`Request.in_line`) and is handed to nobody. The invariant:

- exactly one turn holds the place, from its start until its answer is
  recorded and the place is handed on. Ending a turn (`TeamStore.mark`)
  frees nothing: the place is handed on in one step, to the member that
  answers the same message next (`TeamStore.claim` with ``after``) or to
  the first turn in line (`TeamStore.turn_after` with ``ended``);
- the members named in one message answer one after the other before the
  line moves: what came later never runs between two of them.

A place that nobody handed on (a server that stopped between the two steps,
a turn past its time that nobody closed) is free at its holder's deadline:
the next claim says so (`Claimed.lapsed`) and what follows that turn is run
first. No turn runs beside another.

**A deadline is closed once.** A message whose answer did not come by its
deadline is closed by whoever finds it first: the timer of the deadline,
the message that finds a shared session's place past its time, another
process. `TeamStore.close` decides between them in one step, and answers
the record to one of them alone: its sender is told once. What is closed
is the deadline as it stands (`Request.closed`): a deadline renewed since
is closed in its turn.

`MemoryStore` and `MemoryPresence` hold everything in one process: what a
test uses, and what a server with one process may.
"""

from __future__ import annotations

import asyncio
from typing import (
    Any,
    Awaitable,
    Dict,
    List,
    Literal,
    NamedTuple,
    Optional,
    Protocol,
    Tuple,
)

from pydantic import BaseModel, ConfigDict, Field

from .contract import (
    CLAIM_LEASE_S,
    DEFAULT_MODE,
    EVENT_LOG_ROWS,
    MAX_POST_CHARS,
    MENTIONABLE_ROWS,
    SCOPES,
    TASK_LIFETIME_S,
    Chain,
    Client,
    MemberStatus,
    Mode,
    Reach,
    RequestState,
    RunsAs,
    SessionInvite,
    Sponsor,
    TaskState,
    agent_author,
)
from .safeguards import PersonRate, Safeguard
from .shared import Summary, Turn

__all__ = [
    "Appended",
    "Caller",
    "ChainState",
    "Claimed",
    "EventsRead",
    "Member",
    "MemoryPresence",
    "MemoryStore",
    "Place",
    "Request",
    "SessionRecord",
    "TeamDeliverer",
    "TeamEvent",
    "TeamPresence",
    "TeamStore",
    "task_state",
    "told",
]


class Caller(BaseModel):
    """
    Who calls a team tool, as the server verified it for that call.

    Built by the server from the token it verified and a fresh read of what
    that token's holder may do in the session: never from what a client sent.

    Attributes
    ----------
    person_uid : str
        The person the token names: who a person's call is from, and the
        sponsor of a native agent or an assistant; ``""`` for an agent the
        platform runs.
    agent_uid : str
        The agent that calls, ``""`` when the call is a person's own act.
    name : str
        How the session shows the caller.
    handle : str
        A person's handle, ``""`` for none.
    emoji : str
        An agent's emoji, ``""`` for none.
    runs_as : RunsAs
        The account an agent is run as; its sponsor's for a native agent.
    scopes : frozenset of str
        The scopes of its token (`contract.SCOPES`).
    client : Client or None
        A native agent's or an assistant's client.
    sponsor : Sponsor or None
        A native agent's or an assistant's sponsor.
    client_id : str
        The client that holds the token: a task belongs to the account and
        the client that made it.
    reads : bool
        Whether the caller may read the session of this call.
    writes : bool
        Whether the caller may write in it. For a native agent: whether its
        sponsor still may.
    member : bool
        Whether the agent that calls is a member of the session. For a
        native agent, an assistant or a local agent it is not enough: its
        invite is asked at each call (`shared.admitted`).
    invite : SessionInvite or None
        The invite the server holds for a native agent, an assistant or a
        local agent in the session of this call; ``None`` for none.
    signed_in : bool
        Whether the sponsor signed the client in themselves, in their
        browser, as the server read it in the token it verified. False for a
        caller that signed in with a machine key: its invite must then be
        approved for that key (`shared.admitted`).
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    person_uid: str = ""
    agent_uid: str = ""
    name: str = ""
    handle: str = ""
    emoji: str = ""
    runs_as: RunsAs
    scopes: frozenset[str] = frozenset(SCOPES)
    client: Optional[Client] = None
    sponsor: Optional[Sponsor] = None
    client_id: str = ""
    reads: bool = False
    writes: bool = False
    member: bool = False
    invite: Optional[SessionInvite] = None
    signed_in: bool = False

    @property
    def key(self) -> str:
        """
        Say who the caller is, as the sender of a message is kept.

        Returns
        -------
        str
            ``agent:<uid>:<client>`` or ``person:<uid>:<client>``.
        """
        if self.agent_uid:
            return f"agent:{self.agent_uid.upper()}:{self.client_id}"
        return f"person:{self.person_uid}:{self.client_id}"

    @property
    def native(self) -> bool:
        """
        Whether the caller is a native agent or an assistant: an agent with a sponsor.

        Returns
        -------
        bool
            True for an agent that names its sponsor.
        """
        return bool(self.agent_uid) and self.sponsor is not None

    def author(self, address: str) -> Dict[str, Any]:
        """
        Stamp the caller as the author of what it writes in a session.

        Parameters
        ----------
        address : str
            The session it writes in.

        Returns
        -------
        dict
            An agent's author (`contract.AgentAuthor`, with its client and
            sponsor for a native agent), or a person's
            (``{kind, uid, name, handle}``).
        """
        if not self.agent_uid:
            return {
                "kind": "person",
                "uid": self.person_uid,
                "name": " ".join(self.name.split())[:80] or self.handle or self.person_uid,
                "handle": self.handle or None,
            }
        author: Dict[str, Any] = dict(
            agent_author(self.agent_uid, self.name, self.emoji, address, self.runs_as)
        )
        if self.sponsor is not None:
            author["client"] = self.client or "other"
            author["sponsor"] = {
                "uid": self.sponsor["uid"],
                "name": " ".join(self.sponsor["name"].split())[:80],
            }
        return author


class SessionRecord(BaseModel):
    """
    A session, as the team tools read it.

    Attributes
    ----------
    address : str
        ``<AGENT_ULID>:<SESSION_ULID>``.
    mode : Mode
        Its mode, fixed when it was created.
    runs_as : RunsAs
        The account the session's agent is run as: in session mode, the
        account the session is run as.
    first_member : str
        The ULID of the agent the session was created with: it answers a
        person's message that names nobody.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    address: str
    mode: Mode = DEFAULT_MODE
    runs_as: RunsAs
    first_member: str


class Member(BaseModel):
    """
    An agent that is a member of a session.

    Attributes
    ----------
    agent_uid : str
        Its ULID.
    name : str
        Its name, as people know it.
    mention : str
        What is typed to name it: ``@researcher``.
    emoji : str
        Its emoji, ``""`` for none.
    runs_as : RunsAs
        The account it is run as; its sponsor's for a native agent.
    reach : Reach
        How it is reached: ``runtime`` (the platform runs it), ``a2a`` (it
        is hosted as a server elsewhere) or ``attached`` (a native agent or
        an assistant, which waits for its messages itself).
    running : bool
        For an agent that is called: whether it is running now. A native
        agent's presence is read from its waits (`TeamPresence`).
    client : Client or None
        A native agent's client.
    sponsor : Sponsor or None
        A native agent's sponsor. A native agent is a member only while an
        invite lets it in: revoking the invite removes it.
    session : str
        In team mode, the address of its own session; ``""`` when it has none yet.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    agent_uid: str
    name: str
    mention: str
    emoji: str = ""
    runs_as: RunsAs
    reach: Reach = "runtime"
    running: bool = True
    client: Optional[Client] = None
    sponsor: Optional[Sponsor] = None
    session: str = ""


class Request(BaseModel):
    """
    A message sent to a member: the record its claim, its task and its answer are.

    Attributes
    ----------
    id : str
        The id it is claimed under, once: `contract.turn_key` of the
        session, the message and the member.
    seq : int
        Its place among the session's messages sent, given by the store.
    session : str
        The session it was sent in.
    message_id : str
        The id of the message.
    to : str
        The ULID of the member it is for.
    sender : str
        Who sent it (`Caller.key`): only they read its state or cancel it.
    author : dict
        The sender, as the server stamped it.
    text : str
        What it says, as it was sent.
    chain : Chain or None
        In team mode, where it stands in its chain, written by the server.
    then : tuple of str
        In session mode, the members that answer after this one, in order.
    same_account : bool
        Whether the member is run as the account the session's agent is run
        as: only then is it given the session's recent messages.
    state : RequestState
        ``delivered``, ``read``, ``answered`` or ``refused``.
    answer : str
        The member's answer, once ``answered``.
    answered_by : dict
        The member, as the server stamped it on its answer.
    refusal : str
        Why it was refused, in one sentence for the sender.
    waits_for : str
        Who has to answer before the member goes on, when it stopped on an
        approval; ``""`` otherwise.
    cancelled : bool
        Whether its sender cancelled it.
    created : float
        When it was sent, in seconds.
    deadline : float
        When its answer is due: a later answer is posted with a notice.
        Renewed by each progress post; it does not run while ``waits_for``
        names somebody.
    left : float
        While the member waits for somebody's answer: the seconds its turn
        had left when it stopped, given back when it goes on.
    warned : float
        The deadline its member was told the end of
        (`contract.EVENT_TURN_ENDING`), so it is told once per deadline.
    closed : float
        The deadline it was closed at for want of an answer
        (`TeamStore.close`), so its sender is told once per deadline; 0 for
        one never closed. Written by the store alone.
    progress : int
        The progress posts its member made before its answer.
    person : str
        For a message that no person or agent sent (an item of the board
        that is ready): the person its turn runs for; ``""`` otherwise.
    in_line : bool
        In session mode: whether it waits for the session's place, held by
        another turn. It is handed to nobody, its member answers nothing of
        it, and its time does not run until it is given the place
        (`TeamStore.turn_after`).
    due : float
        For a wake-up's turn: when the occurrence was due; 0 otherwise.
    belongs_to : str
        For a wake-up's turn: the person the wake-up belongs to, told when
        the turn waited in line and did not run; ``""`` otherwise. The turn
        runs for nobody (``person`` stays empty).
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    id: str
    seq: int = 0
    session: str
    message_id: str
    to: str
    sender: str
    author: Dict[str, Any]
    text: str = Field(max_length=MAX_POST_CHARS)
    chain: Optional[Chain] = None
    then: Tuple[str, ...] = ()
    same_account: bool = False
    state: RequestState = "delivered"
    answer: str = ""
    answered_by: Dict[str, Any] = Field(default_factory=dict)
    refusal: str = ""
    waits_for: str = ""
    cancelled: bool = False
    created: float = 0.0
    deadline: float = 0.0
    left: float = 0.0
    warned: float = 0.0
    closed: float = 0.0
    progress: int = 0
    person: str = ""
    in_line: bool = False
    due: float = 0.0
    belongs_to: str = ""


def task_state(request: Request) -> TaskState:
    """
    Say the state of the task a message sent is, as MCP Tasks names it.

    Parameters
    ----------
    request : Request
        The message's record.

    Returns
    -------
    TaskState
        ``cancelled`` for one its sender cancelled, ``completed`` once
        answered, ``failed`` once refused, ``input_required`` while the
        member waits for somebody's answer, ``working`` otherwise.
    """
    if request.cancelled:
        return "cancelled"
    if request.state == "answered":
        return "completed"
    if request.state == "refused":
        return "failed"
    return "input_required" if request.waits_for else "working"


class TeamEvent(BaseModel):
    """
    An event the server publishes to the members that follow it.

    Delivery is at least once: an event told again keeps its ``id`` and its
    ``cursor``, and a member that sees an id again does nothing.

    Attributes
    ----------
    type : str
        One of `contract.EVENT_TYPES`.
    session : str
        The session it happened in.
    id : str
        What names it, the same each time it is told: made from what it is
        about (a message's request id, a wake-up and the time it was due).
    cursor : int
        Its place in the session's log, given by the store: a member saves
        it once it handled the event, and resumes from it. 0 before it is
        logged.
    to : str
        The ULID of the one member it is for; ``""`` for every member, or
        for a person (``person``).
    person : str
        The person it is for, ``""`` for none: an app shows it, no agent
        is told.
    by : str
        The ULID of the agent whose act it tells, ``""`` for a person's or
        the platform's: that agent is never told of it (`told`).
    data : dict
        What it says: a message's request id, a member and its status, an
        item's id. Never the text of a message or of an item: a member
        reads it with a tool. A wake-up carries the note its member wrote
        for itself.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    type: Literal[
        "team.message",
        "team.member_status",
        "team.wake",
        "team.turn_ending",
        "board.item_ready",
        "board.lease_ending",
        "board.item_finished",
        "board.item_blocked",
        "team.wake_lost",
        "board.item_released",
    ]
    session: str
    id: str = Field(min_length=1)
    cursor: int = 0
    to: str = ""
    person: str = ""
    by: str = ""
    data: Dict[str, Any] = Field(default_factory=dict)


def told(event: TeamEvent, agent_uid: str) -> bool:
    """
    Say whether a member is told of an event.

    A member is never told of its own acts (its messages, its answers, its
    status, the items it changed), of an event for another member, or of
    one for a person.

    Parameters
    ----------
    event : TeamEvent
        The event.
    agent_uid : str
        The member.

    Returns
    -------
    bool
        True for an event the member follows.
    """
    if event.by and event.by == agent_uid:
        return False
    if event.to:
        return event.to == agent_uid
    return not event.person


class EventsRead(NamedTuple):
    """What a read of a session's events after a member's cursor answers."""

    #: The events the member is told, oldest first.
    events: List[TeamEvent]
    #: The cursor of the next read: what the member saves.
    cursor: int
    #: Whether events between the member's cursor and the first it is given
    #: are gone from the log: it reads what it missed with ``team_read``.
    truncated: bool = False


class Claimed(NamedTuple):
    """What a claim answers."""

    #: The record held: the one given, or the one claimed before it.
    request: Request
    #: Whether it was claimed already: nothing runs again.
    known: bool = False
    #: Why it was not claimed: ``full`` (too many wait for the member),
    #: ``turns`` (the chain has none left), ``stopped`` (the chain was).
    why: Literal["", "full", "turns", "stopped"] = ""
    #: Session mode, for a turn put in line: the id of the turn that holds the
    #: place when its time is over and nobody handed the place on; ``""``
    #: while the holder runs. Whoever reads it runs what follows that turn.
    lapsed: str = ""


#: Where a turn stands in a session's order when it is claimed: ``""`` in
#: team mode, where turns run side by side; in session mode ``"last"``
#: (behind the turns in line) or ``"next"`` (before them).
Place = Literal["", "last", "next"]


class ChainState(NamedTuple):
    """What the server counted on a chain."""

    #: The agent turns run so far.
    turns: int = 0
    #: Whether a person stopped it.
    stopped: bool = False


class Appended(NamedTuple):
    """What writing a turn of a history answers."""

    #: The turn, with its place.
    turn: Turn
    #: What the turns after the summary weigh now: no read says whether a summary is due.
    tail_tokens: int


class TeamStore(Protocol):
    """Where the state of the team tools is kept. Every read is keyed or bounded."""

    def session(self, address: str, caller: Optional[Caller]) -> Awaitable[Optional[SessionRecord]]:
        """Say a session, ``None`` for one not held.

        ``caller`` is who the call it is read in is from, as the server
        verified it; ``None`` when the platform itself acts.
        """
        ...

    def members(self, address: str, caller: Optional[Caller]) -> Awaitable[List[Member]]:
        """Say the members of a session, `MENTIONABLE_ROWS` at most, in one read.

        ``caller`` as for `session`.
        """
        ...

    def member(
        self, address: str, agent_uid: str, caller: Optional[Caller]
    ) -> Awaitable[Optional[Member]]:
        """Read one member again, by its id: what a delivery is decided on.

        ``caller`` as for `session`.
        """
        ...

    def join(self, address: str, member: Member) -> Awaitable[None]:
        """Hold a native agent, an assistant or a local agent as a member of a session."""
        ...

    def leave(self, address: str, agent_uid: str) -> Awaitable[None]:
        """End an agent's membership of a session; what it wrote stays."""
        ...

    def claim(
        self,
        request: Request,
        *,
        now: float,
        queue: int,
        most_turns: int,
        place: Place,
        after: str = "",
    ) -> Awaitable[Claimed]:
        """Claim a message for its member, once, in one step.

        A message claimed before, its lease standing, is answered as it is
        held (``known``). Else the step refuses a message past ``queue``
        messages not yet handed to the member, and, for a message of a
        chain, one whose chain was stopped or ran ``most_turns`` turns; it
        counts the chain's turn and writes the record.

        ``place`` is ``""`` in team mode: turns run side by side, and
        nothing of a line is read or written. In session mode the same
        step gives the turn the session's one place when no turn holds it,
        or puts it in line: ``"last"`` behind the turns in line, ``"next"``
        before them. A turn in line is written with ``in_line`` set; it
        counts among the ``queue`` of its member, is handed to nobody and
        is not the message its member works on.

        ``after`` is the handover to the member that answers the same
        message next: the id of the turn that ended. When that turn holds
        the place, the claimed turn takes it from it in this same step,
        whatever waits in line.

        A turn that ended still holds the place: only a handover frees it
        (``after`` here, ``ended`` of `turn_after`). For a turn put in
        line, ``lapsed`` names a holder whose time is over and that nobody
        handed on: one answered or refused, or one that waits for no
        approval, past its deadline.
        """
        ...

    def turn_after(
        self, address: str, *, now: float, deadline: float, ended: str
    ) -> Awaitable[Optional[Request]]:
        """Session mode: hand the session's place on to the first turn in line, in one step.

        ``ended`` is the id of the turn that held the place and is over:
        the step takes the place from it and gives it to the first turn in
        line, or leaves it free when no turn waits. ``None`` when another
        turn holds the place (it was handed on already), and when no turn
        waits. Else the turn, out of line, with ``deadline`` as its own:
        its time runs from now. It is then the message its member works on
        (``read``), or the next one its wait is handed (``delivered``).
        """
        ...

    def request(self, request_id: str) -> Awaitable[Optional[Request]]:
        """Say a message sent, by its id."""
        ...

    def open_request(self, address: str, agent_uid: str) -> Awaitable[Optional[Request]]:
        """Say the message a member works on: handed to it and not answered."""
        ...

    def wait_for(
        self, address: str, agent_uid: str, seconds: float, *, now: float
    ) -> Awaitable[Optional[Request]]:
        """Hand a member its next message, marked ``read``, waiting ``seconds`` at most.

        One is handed at a time: none while the member works on another.
        Held open and answered the moment a message comes.
        """
        ...

    def requests_for(
        self, address: str, agent_uid: str, after: int, limit: int
    ) -> Awaitable[List[Request]]:
        """Say the messages sent to a member or by it, after a place, oldest first."""
        ...

    def mark(self, request_id: str, **changes: Any) -> Awaitable[Optional[Request]]:
        """Write what changed of a message sent, in one write, and wake who waits for it.

        A message answered or refused leaves the line it waited in. The
        place it holds in a shared session stays its own until it is
        handed on (`claim` with ``after``, `turn_after`).
        """
        ...

    def close(self, request_id: str, *, now: float) -> Awaitable[Optional[Request]]:
        """Close a message whose answer did not come by its deadline, once, in one step.

        The step answers the record, with ``closed`` set to its deadline,
        when the message is held, neither answered nor refused, not in
        line, waits for nobody's answer, is at its deadline or past it
        (``now``), and was not closed at that deadline before
        (``closed`` is not its ``deadline``). ``None`` otherwise, and
        nothing is written.

        The check and the write of ``closed`` are one step: of two calls
        that come at once, on one process or on two, one is answered the
        record and the other ``None``. A store over a network writes
        ``closed`` on the condition that the record is as it was read (its
        version), and answers ``None`` when another write came first and
        closed it. Nothing else changes: the state, the place the turn
        holds in a shared session and the line are left as they are. It is
        the one read of the record a deadline costs.
        """
        ...

    def wait_answer(self, request_id: str, seconds: float) -> Awaitable[Optional[Request]]:
        """Follow a message to its answer or its refusal, ``seconds`` at most: the record then."""
        ...

    def chain_state(self, address: str, root: str) -> Awaitable[ChainState]:
        """Say what was counted on a chain."""
        ...

    def log_event(self, event: TeamEvent) -> Awaitable[TeamEvent]:
        """Write an event in its session's log, and give it its cursor.

        An event logged before (the same ``id``) is answered as it was
        logged: nothing is written twice. The log keeps
        `contract.EVENT_LOG_ROWS` events.
        """
        ...

    def events_after(
        self, address: str, agent_uid: str, after: int, limit: int
    ) -> Awaitable[EventsRead]:
        """Say the events a member is told (`told`) after its cursor, ``limit`` at most.

        One bounded read. ``truncated`` when events between ``after`` and
        the oldest one kept are gone.
        """
        ...

    def stop_chains(
        self, address: str, sentence: str, *, now: float, root: str = ""
    ) -> Awaitable[int]:
        """Stop the chains running in a session (or the one of ``root``): how many were.

        Asked on purpose alone (`tools.team_stop`, `tools.cancel`): a new
        message stops nothing.

        The messages of those chains not handed to a member yet are refused
        with the sentence. A turn that is running finishes.
        """
        ...

    def append_turn(self, address: str, turn: Turn) -> Awaitable[Appended]:
        """Write one turn of a shared session, give it its place, and move its author's cursor."""
        ...

    def turns_after(self, address: str, seq: int, limit: int) -> Awaitable[List[Turn]]:
        """Say the turns after a place, oldest first, ``limit`` at most."""
        ...

    def summary(self, address: str) -> Awaitable[Optional[Summary]]:
        """Say the shared summary, ``None`` for a history with none."""
        ...

    def set_summary(
        self, address: str, summary: Summary, *, was: int, folded_tokens: int
    ) -> Awaitable[bool]:
        """Write the summary when the one held still covers up to ``was``; else ``False``."""
        ...

    def cursor(self, address: str, agent_uid: str) -> Awaitable[int]:
        """Say the place of a member's last turn, 0 for a member that wrote none."""
        ...


class TeamDeliverer(Protocol):
    """What reaches the members and the people of a session. No agent sees it."""

    def deliver(self, request: Request, member: Member) -> Awaitable[None]:
        """Start a turn of a member that is called (``runtime``, ``a2a``), and return at once.

        The member's answer comes back through `tools.team_reply`. A member
        that cannot be started raises: the message is refused.
        """
        ...

    def post(
        self,
        address: str,
        author: Dict[str, Any],
        text: str,
        *,
        message_id: str,
        reply_to: str,
        late: bool,
        progress: bool,
    ) -> Awaitable[None]:
        """Show a member's post in the session, under its stamped author."""
        ...

    def refuse(self, address: str, reader: str, sentence: str) -> None:
        """Tell a refusal to its sender alone (`Caller.key`); it is no message of the session."""
        ...

    def publish(self, event: TeamEvent) -> None:
        """Publish a logged event to the members that are told of it (`told`); never blocks."""
        ...


class TeamPresence(Protocol):
    """Who is present and what is counted, read from memory: nothing is awaited."""

    def guard(self, address: str, agent_uid: str) -> Safeguard:
        """Say the safeguard of a native agent in a session: its waits, its posts."""
        ...

    def status(self, address: str, agent_uid: str) -> Optional[MemberStatus]:
        """Say what a member said it is doing, ``None`` when it said nothing."""
        ...

    def set_status(self, address: str, agent_uid: str, status: MemberStatus) -> None:
        """Keep what a member says it is doing."""
        ...

    def rate(self, person_uid: str) -> PersonRate:
        """Say the count of the messages a person sends to agents."""
        ...


class MemoryPresence:
    """Presence and counts held in one process."""

    def __init__(self) -> None:
        self._guards: Dict[Tuple[str, str], Safeguard] = {}
        self._status: Dict[Tuple[str, str], MemberStatus] = {}
        self._rates: Dict[str, PersonRate] = {}

    def guard(self, address: str, agent_uid: str) -> Safeguard:
        """
        Say the safeguard of a native agent in a session, made at its first call.

        Parameters
        ----------
        address : str
            The session.
        agent_uid : str
            The agent.

        Returns
        -------
        Safeguard
            Its waits and its posts.
        """
        key = (address, agent_uid)
        guard = self._guards.get(key)
        if guard is None:
            guard = self._guards[key] = Safeguard()
        return guard

    def status(self, address: str, agent_uid: str) -> Optional[MemberStatus]:
        """
        Say what a member said it is doing.

        Parameters
        ----------
        address : str
            The session.
        agent_uid : str
            The member.

        Returns
        -------
        MemberStatus or None
            ``None`` when it said nothing.
        """
        return self._status.get((address, agent_uid))

    def set_status(self, address: str, agent_uid: str, status: MemberStatus) -> None:
        """
        Keep what a member says it is doing.

        Parameters
        ----------
        address : str
            The session.
        agent_uid : str
            The member.
        status : MemberStatus
            ``working``, ``idle`` or ``blocked``.
        """
        self._status[(address, agent_uid)] = status

    def rate(self, person_uid: str) -> PersonRate:
        """
        Say the count of the messages a person sends to agents, made at their first.

        Parameters
        ----------
        person_uid : str
            The person.

        Returns
        -------
        PersonRate
            Their minute.
        """
        rate = self._rates.get(person_uid)
        if rate is None:
            rate = self._rates[person_uid] = PersonRate()
        return rate


class _History:
    """One shared session's history, in memory."""

    __slots__ = ("cursors", "summary", "tail_tokens", "turns")

    def __init__(self) -> None:
        self.turns: List[Turn] = []
        self.summary: Optional[Summary] = None
        self.tail_tokens = 0
        self.cursors: Dict[str, int] = {}


class MemoryStore:
    """
    The state of the team tools, held in one process.

    Every lookup is by key: a message by its id, a member's messages in
    lists of their own, a chain by its root. A wait is an event set the
    moment something comes.
    """

    def __init__(self) -> None:
        self._sessions: Dict[str, SessionRecord] = {}
        self._members: Dict[str, Dict[str, Member]] = {}
        self._requests: Dict[str, Request] = {}
        self._claimed_at: Dict[str, float] = {}
        #: (session, member) -> the ids of the messages not handed to it yet, oldest first.
        self._queued: Dict[Tuple[str, str], List[str]] = {}
        #: (session, member) -> the id of the message it works on.
        self._open: Dict[Tuple[str, str], str] = {}
        #: (session, agent) -> the ids of the messages sent to it or by it, oldest first.
        self._of: Dict[Tuple[str, str], List[str]] = {}
        self._seq: Dict[str, int] = {}
        #: session -> root -> [turns, stopped, started].
        self._chains: Dict[str, Dict[str, List[Any]]] = {}
        self._came: Dict[Tuple[str, str], asyncio.Event] = {}
        self._ended: Dict[str, asyncio.Event] = {}
        self._histories: Dict[str, _History] = {}
        #: session -> its events, oldest first, their cursors in a row.
        #: session -> the id of the turn that holds a shared session's place.
        self._turn: Dict[str, str] = {}
        #: session -> the ids of the turns that wait for the place, first in line first.
        self._line: Dict[str, List[str]] = {}
        self._events: Dict[str, List[TeamEvent]] = {}
        #: session -> the id of an event kept -> the event.
        self._event_ids: Dict[str, Dict[str, TeamEvent]] = {}
        self._cursors: Dict[str, int] = {}

    # --- what a server writes as sessions and members come and go ---------------------------

    def add_session(self, record: SessionRecord) -> None:
        """
        Hold a session.

        Parameters
        ----------
        record : SessionRecord
            The session, with its mode.

        Raises
        ------
        ValueError
            The session is held in another mode: a mode is fixed for a session's life.
        """
        held = self._sessions.get(record.address)
        if held is not None and held.mode != record.mode:
            raise ValueError(
                f"Session {record.address} is in {held.mode} mode: a session's mode is "
                "fixed when it is created."
            )
        self._sessions[record.address] = record
        self._members.setdefault(record.address, {})

    def add_member(self, address: str, member: Member) -> None:
        """
        Hold a member of a session, or what changed of it.

        Parameters
        ----------
        address : str
            The session.
        member : Member
            The member.

        Raises
        ------
        ValueError
            The session holds `MENTIONABLE_ROWS` members already.
        """
        members = self._members.setdefault(address, {})
        if member.agent_uid not in members and len(members) >= MENTIONABLE_ROWS:
            raise ValueError(f"A session holds {MENTIONABLE_ROWS} members at most.")
        members[member.agent_uid] = member

    # --- TeamStore --------------------------------------------------------------------------

    async def session(self, address: str, caller: Optional[Caller]) -> Optional[SessionRecord]:
        """
        Say a session.

        Parameters
        ----------
        address : str
            Its address.
        caller : Caller or None
            Who the call is from; everything is held here, so it changes nothing.

        Returns
        -------
        SessionRecord or None
            ``None`` for one not held.
        """
        return self._sessions.get(address)

    async def members(self, address: str, caller: Optional[Caller]) -> List[Member]:
        """
        Say the members of a session.

        Parameters
        ----------
        address : str
            The session.
        caller : Caller or None
            Who the call is from; everything is held here, so it changes nothing.

        Returns
        -------
        list of Member
            `MENTIONABLE_ROWS` at most.
        """
        return list(self._members.get(address, {}).values())[:MENTIONABLE_ROWS]

    async def member(
        self, address: str, agent_uid: str, caller: Optional[Caller]
    ) -> Optional[Member]:
        """
        Read one member, by its id.

        Parameters
        ----------
        address : str
            The session.
        agent_uid : str
            The member.
        caller : Caller or None
            Who the call is from; everything is held here, so it changes nothing.

        Returns
        -------
        Member or None
            ``None`` for an agent that is no member.
        """
        return self._members.get(address, {}).get(agent_uid)

    async def join(self, address: str, member: Member) -> None:
        """
        Hold an agent as a member of a session.

        Parameters
        ----------
        address : str
            The session.
        member : Member
            The member.
        """
        self.add_member(address, member)

    async def leave(self, address: str, agent_uid: str) -> None:
        """
        End an agent's membership of a session.

        Parameters
        ----------
        address : str
            The session.
        agent_uid : str
            The member.
        """
        self._members.get(address, {}).pop(agent_uid, None)

    async def claim(
        self,
        request: Request,
        *,
        now: float,
        queue: int,
        most_turns: int,
        place: Place,
        after: str = "",
    ) -> Claimed:
        """
        Claim a message for its member, once, in one step.

        Parameters
        ----------
        request : Request
            The message.
        now : float
            The time, in seconds.
        queue : int
            The messages not yet handed to the member, at most.
        most_turns : int
            The agent turns of a chain, at most.
        place : Place
            ``""`` in team mode; in session mode ``"last"`` or ``"next"``:
            where the turn stands in line when another holds the session's place.
        after : str
            The id of the turn that ended, for the member that answers the
            same message next: the place is taken from it when it holds it.

        Returns
        -------
        Claimed
            The record held, whether it was claimed before, or why it was
            not; for a turn put in line, the holder whose time is over.
        """
        held = self._requests.get(request.id)
        if held is not None and (
            held.state in ("answered", "refused")
            or now - self._claimed_at[request.id] < CLAIM_LEASE_S
        ):
            return Claimed(held, known=True)
        key = (request.session, request.to)
        queued = self._queued.setdefault(key, [])
        if request.state == "delivered" and len(queued) >= queue:
            return Claimed(request, why="full")
        line: List[str] = []
        waits = False
        lapsed = ""
        if place:
            line = self._line.setdefault(request.session, [])
            holder = self._turn.get(request.session, "")
            holds = self._requests.get(holder)
            # The place is its own already, nobody's, or handed to it by the turn that ended.
            waits = not (holder == request.id or holds is None or (after and holder == after))
            if waits and request.id not in line:
                behind = sum(1 for waiting in line if self._requests[waiting].to == request.to)
                if request.state != "delivered" and behind >= queue:
                    return Claimed(request, why="full")
            if waits and holds is not None and self._over(holds, now):
                lapsed = holder
        if request.chain is not None:
            why = self._count_turn(request.session, request.chain.root, now, most_turns)
            if why:
                return Claimed(request, why=why)
        seq = self._seq[request.session] = self._seq.get(request.session, 0) + 1
        kept = request.model_copy(update={"seq": seq, "in_line": waits})
        self._requests[kept.id] = kept
        self._claimed_at[kept.id] = now
        if held is None:
            self._of.setdefault(key, []).append(kept.id)
            asker = kept.chain.asker if kept.chain is not None else ""
            if asker:
                self._of.setdefault((kept.session, asker), []).append(kept.id)
        if waits:
            if kept.id not in line:
                line.insert(0 if place == "next" else len(line), kept.id)
        elif place:
            self._turn[kept.session] = kept.id
            if kept.id in line:
                line.remove(kept.id)
        if kept.state == "delivered":
            if kept.id not in queued:
                queued.append(kept.id)
            if not waits:
                self._event(key).set()
        elif not waits:
            self._open[key] = kept.id
        return Claimed(kept, lapsed=lapsed)

    @staticmethod
    def _over(holder: Request, now: float) -> bool:
        """Whether the time of the turn that holds a shared session's place is over.

        One that ended keeps the place for its handover until its deadline;
        the time of one that runs does not pass while it waits for
        somebody's answer.
        """
        if holder.state in ("answered", "refused"):
            return now >= holder.deadline
        return not holder.waits_for and now >= holder.deadline

    async def turn_after(
        self, address: str, *, now: float, deadline: float, ended: str
    ) -> Optional[Request]:
        """
        Hand a shared session's place on to the first turn in line.

        Parameters
        ----------
        address : str
            The session.
        now : float
            The time, in seconds.
        deadline : float
            When the answer of the turn given the place is due.
        ended : str
            The id of the turn that held the place and is over.

        Returns
        -------
        Request or None
            The turn, out of line; ``None`` when another turn holds the
            place, and when no turn waits.
        """
        holder = self._turn.get(address, "")
        if holder and holder != ended and holder in self._requests:
            return None
        self._turn.pop(address, None)
        line = self._line.get(address) or []
        while line:
            held = self._requests.get(line.pop(0))
            if held is None or not held.in_line or held.state in ("answered", "refused"):
                continue
            started = held.model_copy(update={"in_line": False, "deadline": deadline})
            self._requests[started.id] = started
            self._turn[address] = started.id
            key = (address, started.to)
            if started.state == "delivered":
                self._event(key).set()
            else:
                self._open[key] = started.id
            return started
        return None

    async def request(self, request_id: str) -> Optional[Request]:
        """
        Say a message sent.

        Parameters
        ----------
        request_id : str
            Its id.

        Returns
        -------
        Request or None
            ``None`` for one not held.
        """
        return self._requests.get(request_id)

    def _count_turn(
        self, address: str, root: str, now: float, most_turns: int
    ) -> Literal["", "turns", "stopped"]:
        """Count one agent turn of a chain, or say why it is not counted."""
        state = self._chains.setdefault(address, {}).setdefault(root, [0, False, now])
        if state[1]:
            return "stopped"
        if state[0] >= most_turns:
            return "turns"
        state[0] += 1
        return ""

    def _working_on(self, key: Tuple[str, str], now: Optional[float]) -> Optional[Request]:
        """The message a member works on, ``None`` once answered or past its deadline.

        A deadline does not run while the member waits for somebody's answer.
        """
        held = self._requests.get(self._open.get(key, ""))
        if held is None or held.state != "read" or held.in_line:
            return None
        if now is not None and not held.waits_for and now >= held.deadline:
            return None
        return held

    async def open_request(self, address: str, agent_uid: str) -> Optional[Request]:
        """
        Say the message a member works on.

        Parameters
        ----------
        address : str
            The session.
        agent_uid : str
            The member.

        Returns
        -------
        Request or None
            The one handed to it and not answered; ``None`` for none.
        """
        return self._working_on((address, agent_uid), None)

    def _event(self, key: Tuple[str, str]) -> asyncio.Event:
        """The event set when a message comes for a member."""
        event = self._came.get(key)
        if event is None:
            event = self._came[key] = asyncio.Event()
        return event

    def _hand(self, key: Tuple[str, str], now: float) -> Optional[Request]:
        """Hand a member its oldest message not handed yet, unless it works on one."""
        if self._working_on(key, now) is not None:
            return None
        queued = self._queued.get(key) or []
        for request_id in list(queued):
            held = self._requests.get(request_id)
            if held is not None and held.state == "delivered" and held.in_line:
                # It waits for the session's place: it is handed when its turn comes.
                continue
            queued.remove(request_id)
            if held is not None and held.state == "delivered":
                handed = held.model_copy(update={"state": "read"})
                self._requests[handed.id] = handed
                self._open[key] = handed.id
                return handed
        return None

    async def wait_for(
        self, address: str, agent_uid: str, seconds: float, *, now: float
    ) -> Optional[Request]:
        """
        Hand a member its next message, waiting for it.

        Parameters
        ----------
        address : str
            The session.
        agent_uid : str
            The member.
        seconds : float
            How long to wait at most.
        now : float
            The time, in seconds.

        Returns
        -------
        Request or None
            The message, marked ``read``; ``None`` when none came.
        """
        key = (address, agent_uid)
        handed = self._hand(key, now)
        if handed is not None or seconds <= 0:
            return handed
        event = self._event(key)
        event.clear()
        try:
            await asyncio.wait_for(event.wait(), seconds)
        except asyncio.TimeoutError:
            return None
        return self._hand(key, now)

    async def requests_for(
        self, address: str, agent_uid: str, after: int, limit: int
    ) -> List[Request]:
        """
        Say the messages sent to a member or by it.

        Parameters
        ----------
        address : str
            The session.
        agent_uid : str
            The member.
        after : int
            The place after which they are read.
        limit : int
            How many at most.

        Returns
        -------
        list of Request
            Oldest first.
        """
        found: List[Request] = []
        for request_id in self._of.get((address, agent_uid), []):
            held = self._requests[request_id]
            if held.seq > after:
                found.append(held)
                if len(found) == limit:
                    break
        return found

    async def mark(self, request_id: str, **changes: Any) -> Optional[Request]:
        """
        Write what changed of a message sent.

        Parameters
        ----------
        request_id : str
            Its id.
        **changes : Any
            The fields that changed (``state``, ``answer``, ``answered_by``,
            ``refusal``, ``waits_for``, ``cancelled``, ``deadline``, ``left``,
            ``warned``, ``progress``). A message answered or refused leaves
            the line; the place it holds is handed on, never freed here.

        Returns
        -------
        Request or None
            The record as it is now; ``None`` for one not held.
        """
        held = self._requests.get(request_id)
        if held is None:
            return None
        marked = held.model_copy(update=changes)
        self._requests[request_id] = marked
        if marked.state in ("answered", "refused"):
            key = (marked.session, marked.to)
            queued = self._queued.get(key)
            if queued and request_id in queued:
                queued.remove(request_id)
            line = self._line.get(marked.session)
            if line and request_id in line:
                line.remove(request_id)
            ended = self._ended.pop(request_id, None)
            if ended is not None:
                ended.set()
            # The member is free: the next message waiting for it is handed.
            if self._queued.get(key):
                self._event(key).set()
        return marked

    async def close(self, request_id: str, *, now: float) -> Optional[Request]:
        """
        Close a message whose answer did not come by its deadline, once.

        Parameters
        ----------
        request_id : str
            Its id.
        now : float
            The time, in seconds.

        Returns
        -------
        Request or None
            The record, closed at its deadline, for the one call that
            closes it; ``None`` for a message not held, answered, refused,
            in line, waiting for somebody's answer, not due, or closed at
            this deadline before.
        """
        held = self._requests.get(request_id)
        if held is None or held.state in ("answered", "refused") or held.in_line:
            return None
        if held.waits_for or now < held.deadline or held.closed == held.deadline:
            return None
        closed = held.model_copy(update={"closed": held.deadline})
        self._requests[request_id] = closed
        return closed

    async def wait_answer(self, request_id: str, seconds: float) -> Optional[Request]:
        """
        Follow a message to its answer or its refusal.

        Parameters
        ----------
        request_id : str
            Its id.
        seconds : float
            How long to wait at most.

        Returns
        -------
        Request or None
            The record as it is then; ``None`` for one not held.
        """
        held = self._requests.get(request_id)
        if held is None or held.state in ("answered", "refused") or seconds <= 0:
            return held
        ended = self._ended.get(request_id)
        if ended is None:
            ended = self._ended[request_id] = asyncio.Event()
        try:
            await asyncio.wait_for(ended.wait(), seconds)
        except asyncio.TimeoutError:
            pass
        return self._requests.get(request_id)

    async def chain_state(self, address: str, root: str) -> ChainState:
        """
        Say what was counted on a chain.

        Parameters
        ----------
        address : str
            The session.
        root : str
            The id of the person's message the chain started with.

        Returns
        -------
        ChainState
            Its turns, and whether it was stopped.
        """
        state = self._chains.get(address, {}).get(root)
        return ChainState(state[0], state[1]) if state else ChainState()

    async def log_event(self, event: TeamEvent) -> TeamEvent:
        """
        Write an event in its session's log, and give it its cursor.

        Parameters
        ----------
        event : TeamEvent
            The event.

        Returns
        -------
        TeamEvent
            The event with its cursor: the one logged before for an id seen again.
        """
        ids = self._event_ids.setdefault(event.session, {})
        known = ids.get(event.id)
        if known is not None:
            return known
        cursor = self._cursors[event.session] = self._cursors.get(event.session, 0) + 1
        logged = event.model_copy(update={"cursor": cursor})
        log = self._events.setdefault(event.session, [])
        log.append(logged)
        ids[logged.id] = logged
        if len(log) > EVENT_LOG_ROWS:
            ids.pop(log.pop(0).id, None)
        return logged

    async def events_after(
        self, address: str, agent_uid: str, after: int, limit: int
    ) -> EventsRead:
        """
        Say the events a member is told after its cursor.

        Parameters
        ----------
        address : str
            The session.
        agent_uid : str
            The member.
        after : int
            Its cursor: the place of the last event it handled, 0 for none.
        limit : int
            How many at most.

        Returns
        -------
        EventsRead
            The events, the cursor of the next read, and whether events
            between ``after`` and the oldest one kept are gone.
        """
        log = self._events.get(address) or []
        head = self._cursors.get(address, 0)
        if not log:
            return EventsRead([], min(max(after, 0), head), after < head)
        first = log[0].cursor
        found: List[TeamEvent] = []
        cursor = max(after, first - 1)
        # A cursor is an index: the read starts where the member stopped, never at the start.
        for event in log[max(0, after - first + 1) :]:
            cursor = event.cursor
            if told(event, agent_uid):
                found.append(event)
                if len(found) == limit:
                    break
        return EventsRead(found, min(cursor, head), after < first - 1)

    async def stop_chains(self, address: str, sentence: str, *, now: float, root: str = "") -> int:
        """
        Stop the chains running in a session.

        Parameters
        ----------
        address : str
            The session.
        sentence : str
            What the messages not handed yet are refused with.
        now : float
            The time, in seconds.
        root : str
            The one chain to stop; every chain of the session when ``""``.

        Returns
        -------
        int
            How many chains were stopped.
        """
        chains = self._chains.get(address, {})
        stopped = set()
        for name in [root] if root else list(chains):
            state = chains.get(name)
            if state is None:
                continue
            if now - state[2] > TASK_LIFETIME_S:
                # Past its task's life: nothing of it runs any more.
                del chains[name]
            elif not state[1]:
                state[1] = True
                stopped.add(name)
        if stopped:
            for key, queued in self._queued.items():
                if key[0] != address:
                    continue
                for request_id in list(queued):
                    held = self._requests[request_id]
                    if held.chain is not None and held.chain.root in stopped:
                        await self.mark(request_id, state="refused", refusal=sentence)
        return len(stopped)

    async def append_turn(self, address: str, turn: Turn) -> Appended:
        """
        Write one turn of a shared session.

        Parameters
        ----------
        address : str
            The session.
        turn : Turn
            The turn.

        Returns
        -------
        Appended
            The turn with its place, and what the turns after the summary weigh.
        """
        history = self._histories.setdefault(address, _History())
        placed = turn.model_copy(update={"seq": len(history.turns) + 1})
        history.turns.append(placed)
        history.tail_tokens += placed.tokens
        if placed.author.get("kind") == "agent":
            history.cursors[str(placed.author.get("uid") or "")] = placed.seq
        return Appended(placed, history.tail_tokens)

    async def turns_after(self, address: str, seq: int, limit: int) -> List[Turn]:
        """
        Say the turns after a place.

        Parameters
        ----------
        address : str
            The session.
        seq : int
            The place.
        limit : int
            How many at most.

        Returns
        -------
        list of Turn
            Oldest first.
        """
        history = self._histories.get(address)
        # A turn's place is its index plus one: a slice, never a scan.
        return history.turns[seq : seq + limit] if history is not None else []

    async def summary(self, address: str) -> Optional[Summary]:
        """
        Say the shared summary.

        Parameters
        ----------
        address : str
            The session.

        Returns
        -------
        Summary or None
            ``None`` for a history with none.
        """
        history = self._histories.get(address)
        return history.summary if history is not None else None

    async def set_summary(
        self, address: str, summary: Summary, *, was: int, folded_tokens: int
    ) -> bool:
        """
        Write the summary when the one held still covers up to ``was``.

        Parameters
        ----------
        address : str
            The session.
        summary : Summary
            The new summary.
        was : int
            The place the summary held covered when the new one was made, 0 for none.
        folded_tokens : int
            What the turns it takes in weigh.

        Returns
        -------
        bool
            ``False`` when another summary was written meanwhile: nothing is written.
        """
        history = self._histories.setdefault(address, _History())
        if (history.summary.upto if history.summary is not None else 0) != was:
            return False
        history.summary = summary
        history.tail_tokens = max(0, history.tail_tokens - folded_tokens)
        return True

    async def cursor(self, address: str, agent_uid: str) -> int:
        """
        Say the place of a member's last turn.

        Parameters
        ----------
        address : str
            The session.
        agent_uid : str
            The member.

        Returns
        -------
        int
            0 for a member that wrote none.
        """
        history = self._histories.get(address)
        return history.cursors.get(agent_uid, 0) if history is not None else 0
