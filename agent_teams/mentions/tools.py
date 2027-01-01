# Copyright (c) 2025-2026 Datalayer, Inc.
#
# BSD 3-Clause License

"""The team tools, with no transport: what a server wires to MCP.

Every agent of a team calls the same tools (`contract.TEAM_TOOLS`), served
by one server: a native agent, an assistant and the agents the platform
runs. An agent never calls another agent: it calls a tool, and the server
delivers the message. Each tool is a function here, given a `Team` (a
store, a deliverer, a presence: `mentions.store`), the `Caller` the server
verified for that call, and the tool's input. It answers the tool's output,
or raises `TeamRefused`: one sentence, for the caller alone.

| Tool | Function | Scope |
| --- | --- | --- |
| ``team_join`` | `team_join` | ``teams:message`` |
| ``team_leave`` | `team_leave` | ``teams:message`` |
| ``team_members`` | `team_members` | ``teams:read`` |
| ``team_read`` | `team_read` | ``teams:read`` |
| ``team_status`` | `team_status` | ``teams:read`` |
| ``team_wait`` | `team_wait` | ``teams:read`` |
| ``team_ask`` | `team_ask` | ``teams:message`` |
| ``team_send`` | `team_send` | ``teams:message`` |
| ``team_request_status`` | `team_request_status` | ``teams:read`` |
| ``team_reply`` | `team_reply` | ``teams:message`` |
| ``team_wake`` | `team_wake` | ``teams:message`` |
| ``team_stop`` | `team_stop` | ``teams:message`` |

Every tool takes the session's address (``<AGENT_ULID>:<SESSION_ULID>``):
a native agent may be a member of several sessions at once.

Beside them, what a server calls itself: `person_said` when a person writes
in a session (who answers, the chain it starts, the ordered turns of
session mode), `cancel` for a task's cancellation, `follow` for the events
after a member's cursor, `waiting` and `resumed` around a person's
approval (an agent the platform runs says both itself, with
``team_status``), `turn_ending` and `overdue` at the two times of a turn's
deadline, `wakes_due` at each tick of the scheduler and `writes_no_more`
when a person loses a session.

**Following without missing anything.** Every event is written in its
session's log and carries its cursor and an id that is the same each time
it is told (`store.TeamEvent`). A member resumes from its cursor
(`follow`); a gap is said (``truncated``), and repaired with ``team_read``,
which is complete. A member is never told of its own messages, answers or
status (`store.told`). A progress post is no event: it wakes nobody.
Events are read no more often than every `EVENT_POLL_S` seconds.

**A turn's time.** A member has `MENTION_DEADLINE_S` to answer. Each
progress post renews it; it does not run while the turn waits for a
person's approval; the member is told when `TURN_ENDING_S` are left
(`contract.EVENT_TURN_ENDING`). Every agent posts one answer a message,
and at most `ATTACHED_PROGRESS_POSTS` progress posts before it.

**What starts a turn.** A message, the answer to one, a wake-up that is
due (`wakes_due`) and an item of the board that is ready for its assignee
(`mentions.board`). The last two are handed to their member as a message
is: claimed once, with a turn's time, answered with ``team_reply``. A
wake-up's turn holds no message of a person: it asks no other agent. For a
native agent that is away, a wake-up and a ready item wait, and are handed
over at its next wait: also a wake-up whose turn waited in line and came
while the agent was away, which is refused at once and kept while the
wake-up still exists (`_not_run`). Nothing starts an agent: a wake-up that
comes while its member, an agent the platform runs, is not running is
lost, and the person it belongs to is told once a loss
(`contract.EVENT_WAKE_LOST`): again only when the wake-up ran since. So is
one of a native agent that nothing is left to keep with (it fired once),
or that was handed over and missed again: no occurrence ends untold.

**One turn at a time in session mode.** A shared session has one place,
held by the turn that runs. Every turn takes its place in the session's
order: a person's message, the member that answers after another, a
wake-up's turn and a ready item's turn alike. One claimed while another
holds the place waits in line. A turn in line is read ``delivered`` by its
sender, its member answers nothing of it (``team_reply`` is refused), and
its time runs from the moment it is given the place. Two things hold,
whatever comes while a turn ends:

- **exactly one turn holds the place**, from its start until its answer is
  recorded and the place is handed on. An answer, a refusal and a deadline
  free nothing by themselves: `team_reply` writes the answer, shows it,
  writes it in the history, and only then hands the place on (`_next`), in
  one step of the store. A message that comes meanwhile waits in line;
- **the members named in one message answer before the line moves.** The
  place goes from one to the next of them (`store.TeamStore.claim` with
  ``after``), a member that cannot answer or cannot be started is passed
  over, and only once that order is finished is the place the first turn
  in line's (`store.TeamStore.turn_after`). The same holds for a turn in
  line whose member cannot answer when its turn comes: the members named
  after it are tried before the turn behind it.

A turn that ended keeps the place `HANDOVER_S` for its handover. A place
nobody handed on (a server that stopped between the answer and the
handover, a turn past its time that nobody closed) is taken up by the next
message that comes: its claim says the holder's time is over
(`store.Claimed.lapsed`), and what follows that turn is run first. A
deadline is closed, and its sender told, once: the timer of the deadline
and the message that finds it are decided in one step of the store
(`store.TeamStore.close`).

**What holds, whoever calls.** A scope is checked before anything is read.
A native agent, an assistant or a local agent is let in by its invite,
asked at each call (`shared.admitted`): a sign-in alone lets no agent in,
and ``team_join`` makes it a member under that invite. The author of a
message is stamped from the caller the server verified (`Caller.author`),
never from an input. No input has a field for a chain: the server writes
it (`contract.Chain`). An agent asks another only within its chain's bounds
(`mentions.chain`), and never in session mode. A message to a member that
cannot answer is refused at once, never held. A chain is stopped on purpose
alone: a new message stops nothing. A native agent reads and writes
messages and nothing else: it stops no chain.

**Speed.** A call that is refused on its input, its scope, its caller or
its invite reads nothing. A message sent costs one read of the session,
the member and the message the caller works on, made at once, then one
claim that checks the queue, counts the chain and writes the record in one
step. An answer is one write that wakes whoever follows it, and what is
shown and kept after it is written at once. Presence and counts are read
from memory. A wait is held open, never polled: the wait of a member that
was present all along asks the store for its next message and nothing
else, and only one that was away reads what was kept for it (the wake-ups
it missed, the ready items assigned to it). In session mode the end of a
turn is one handover: one claim for the member named next (and the read of
that member), or one ask for the turn in line; a turn put in line is one
claim and nothing more. Team mode has no line: nothing of it is read or
written. A deadline that is closed costs what it did: the step that decides
who closes it is the one read of its record, and a deadline closed already,
or not due, is that one call.
"""

from __future__ import annotations

import asyncio
import hashlib
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import (
    Any,
    Awaitable,
    Callable,
    Coroutine,
    Dict,
    List,
    Literal,
    Optional,
    Sequence,
    Set,
    Tuple,
)

from pydantic import BaseModel, ConfigDict, Field

from . import chain as chains
from .contract import (
    ATTACHED_PROGRESS_POSTS,
    BOARD_LEASE_S,
    BOARD_ROWS,
    EVENT_MEMBER_STATUS,
    EVENT_MESSAGE,
    EVENT_POLL_S,
    EVENT_TURN_ENDING,
    EVENT_WAKE,
    EVENT_WAKE_LOST,
    MAX_CHAIN_TURNS,
    MAX_MENTIONS,
    MAX_POST_CHARS,
    MENTION_DEADLINE_S,
    QUEUED_MENTIONS,
    READ_ROWS,
    SCOPE_MESSAGE,
    SCOPE_READ,
    SESSION_MODE,
    SHARED_READ_ROWS,
    TASK_LIFETIME_S,
    TEAM_ASK,
    TEAM_JOIN,
    TEAM_LEAVE,
    TEAM_MEMBERS,
    TEAM_MODE,
    TEAM_READ,
    TEAM_REPLY,
    TEAM_REQUEST_STATUS,
    TEAM_SEND,
    TEAM_STATUS,
    TEAM_STOP,
    TEAM_WAIT,
    TEAM_WAIT_SECONDS,
    TEAM_WAKE,
    TURN_ENDING_S,
    WAKE_DUE_ROWS,
    WAKE_NOTE_CHARS,
    WAKE_PENDING,
    WAKE_SESSION_PENDING,
    AgentPost,
    Chain,
    Client,
    MemberStatus,
    Mode,
    Reach,
    RequestState,
    TaskState,
    agent_author,
    agent_said_by,
    same_account,
    tool_named,
    turn_key,
)
from .envelope import quoted_for_model, quoted_post, quoted_turn
from .mentionable import mention_of
from .names import mention_key, named_in
from .safeguards import MENTION_ANSWERED, PROGRESS_SPENT, PersonRate, PostRefused, not_attached
from .shared import (
    Summarise,
    ToolLine,
    admitted,
    agent_turn,
    fold,
    may_join,
    person_turn,
    read_from,
    summary_due,
    turn_order,
)
from .store import (
    Caller,
    Member,
    Place,
    Request,
    SessionRecord,
    TeamDeliverer,
    TeamEvent,
    TeamPresence,
    TeamStore,
    task_state,
)
from .wake import (
    TOO_MANY,
    TOO_MANY_A_SESSION,
    BadSchedule,
    TeamScheduler,
    WakeUp,
    fire,
    first_due,
    parse,
    repeat_ends,
)

__all__ = [
    "AskIn",
    "AskOut",
    "Followed",
    "Handed",
    "JoinIn",
    "JoinOut",
    "LeaveIn",
    "LeaveOut",
    "MemberOut",
    "MembersIn",
    "MembersOut",
    "ReadIn",
    "ReadMessage",
    "ReadOut",
    "ReplyIn",
    "ReplyOut",
    "RequestStatusIn",
    "RequestStatusOut",
    "Said",
    "SendIn",
    "SendOut",
    "StatusIn",
    "StatusOut",
    "StopIn",
    "StopOut",
    "Team",
    "TeamRefused",
    "WaitIn",
    "WaitOut",
    "WakeIn",
    "WakeLine",
    "WakeOut",
    "cancel",
    "follow",
    "overdue",
    "person_said",
    "resumed",
    "team_ask",
    "team_join",
    "team_leave",
    "team_members",
    "team_read",
    "team_reply",
    "team_request_status",
    "team_send",
    "team_status",
    "team_stop",
    "team_wait",
    "team_wake",
    "turn_ending",
    "waiting",
    "wakes_due",
    "writes_no_more",
]

#: Said to a caller whose token lacks the scope of the tool it calls.
NO_SCOPE = "Your sign-in does not give {scope}: {tool} is not yours to call."
#: Said to a caller that may not read, or write in, the session it names.
NOT_READ = "You do not read that session."
NOT_WRITTEN = "You do not write in that session."
#: Said to a caller that is no agent of the session, where one is asked.
NOT_A_MEMBER = (
    "Only an agent that is a member of the session calls {tool}: join it first (team_join)."
)
#: Said to an agent the platform runs that calls `team_join` or `team_leave`.
JOINS_BY_MESSAGE = (
    "An agent the platform runs is a member of a session by the message that names "
    "it: {tool} is for a native agent, an assistant or a local agent, under its invite."
)
#: Said of a session the server does not hold.
NO_SESSION = "No such session."
#: Said of a name or an id that is no member's.
NO_MEMBER = "@{name} is no member of this session."
#: Said to an agent that sends itself a message.
YOURSELF = "You are @{name}: a message to yourself runs nothing."
#: Said of a member the platform runs that is not running.
NOT_RUNNING = "@{name} is not running: it was not run."
#: Said of a message, or an answer, past `MAX_POST_CHARS`.
TOO_LONG = "A message is {most} characters at most: this one has {said}."
#: Said of a message that says nothing.
EMPTY = "A message says something."
#: Said when too many messages wait for a native agent.
TOO_MANY_WAITING = (
    "@{name} has {most} messages waiting behind the one it works on: try again later."
)
#: Said of a member that could not be started.
NOT_STARTED = "@{name} was not run: {reason}"
#: Said of a message that is not the caller's to read, answer or cancel.
NOT_YOURS = "No such message of yours in that session."
#: Said to an agent that answers a message refused before it answered.
REFUSED_ALREADY = "That message was refused: there is nothing to answer."
#: The most characters of who a turn waits for (`StatusIn.waits_for`).
WAITS_FOR_CHARS = 200
#: Said to a caller of ``team_status`` that names a message with a status that says
#: nothing of a turn's time, or that is blocked on nobody.
STATUS_OF_A_TURN = (
    "A status that names a message is blocked, with who it waits for, or working: "
    "a turn's time stops while it waits for a person's approval, and runs again after."
)
#: Said to a caller of ``team_status`` that says who it waits for and names no message.
WAITS_NAMES_A_MESSAGE = "Say the message that waits (request_id) with who it waits for."
#: Said to a native agent that stops a turn's time: its approvals are its own client's.
NO_WAIT_FOR_NATIVE = (
    "The time of a turn stops only for an agent the platform runs, while it waits for a "
    "person's approval."
)
#: Said to an agent that answers, in session mode, a message whose turn has not come.
NOT_YOUR_TURN = (
    "That message waits for its turn in the session: answer it once it is handed to you."
)
#: How long, in seconds, a turn that ended keeps a shared session's place for
#: its handover: the answer is recorded and the place handed on well within
#: it; past it, a place nobody handed on is taken up by the next message.
HANDOVER_S = 60
#: Said to an agent that calls `team_stop`.
ONLY_A_PERSON_STOPS = (
    "Only a person stops the chains of a session: an agent reads and writes "
    "messages, and nothing else."
)
#: Said of the agents a person's message names past `MAX_MENTIONS`.
OVER_THE_CAP = "@{name} was not run: one message runs at most {most} agents."
#: What a message a task's owner cancelled is refused with.
CANCELLED = "The message was cancelled by its sender."
#: What a message with no answer at its deadline tells its sender.
NO_ANSWER = "@{name} did not answer in time."
#: Said to a server that serves wake-ups with no scheduler.
NO_SCHEDULER = "Wake-ups are not served here."
#: Said to an agent that sets a wake-up while it answers no message of a person.
WAKE_NEEDS_A_PERSON = (
    "A wake-up is set while you answer a message a person started, or by a person: "
    "it runs for them. You are answering none now."
)
#: Said to a person who sets a wake-up and names no member.
WAKE_NAMES_A_MEMBER = "Name the member the wake-up is for."
#: Said of a wake-up that is not the caller's to end or renew.
NO_WAKE = "No such wake-up of yours in that session."
#: Said of a wake-up with no note.
WAKE_SAYS_WHY = "A wake-up carries a note you write for yourself: what to do when it comes."
#: Said to an agent that renews a wake-up.
ONLY_ITS_PERSON_RENEWS = (
    "Only the person a repeating wake-up runs for renews it: it ends on its own otherwise."
)


class TeamRefused(Exception):
    """
    What a team tool refuses, in one sentence for the caller alone.

    It is no message of the session: nobody else reads it.

    Parameters
    ----------
    sentence : str
        Why, and what to do.
    why : str
        Why, as a test and a log name it.
    holds : Request or None
        In session mode, the turn that was claimed, could not be started
        and holds the session's place: whoever catches it hands the place
        on (`_deliver` does).

    Attributes
    ----------
    followed : Request or None
        The turn of the member named next in the same message, started in
        its stead.
    """

    def __init__(self, sentence: str, why: str = "", *, holds: Optional[Request] = None) -> None:
        super().__init__(sentence)
        self.sentence = sentence
        self.why = why
        self.holds = holds
        self.followed: Optional[Request] = None


_SPAWNED: Set["asyncio.Task[Any]"] = set()


def _spawn(work: Coroutine[Any, Any, Any]) -> None:
    """Run work beside the call that asked it, held until it ends."""
    task = asyncio.get_running_loop().create_task(work)
    _SPAWNED.add(task)
    task.add_done_callback(_SPAWNED.discard)


@dataclass(frozen=True)
class Team:
    """
    What a server gives the team tools.

    Attributes
    ----------
    store : TeamStore
        Where their state is kept.
    deliverer : TeamDeliverer
        What reaches the members and the people of a session.
    presence : TeamPresence
        Who is present and what is counted, in memory.
    redact : callable
        ``(text) -> text``: withholds every credential of a text.
    summarise : Summarise or None
        ``(address, summary, turns) -> text``: what writes the shared
        summary of a session-mode history, told the session it is for;
        with none, a history is never summarised.
    now : callable
        The time, in seconds since the epoch: one clock for everything a
        server holds, and what an invite's end is compared with.
    new_id : callable
        Makes the id of a message.
    spawn : callable
        Runs a coroutine beside the call that asked it (the summary).
    scheduler : TeamScheduler or None
        Where wake-ups are kept and found when due: the platform's
        scheduler. With none, ``team_wake`` is refused.
    person_writes : callable or None
        ``(person_uid, address) -> bool``, awaited: whether a person still
        writes in a session, read afresh. What a wake-up that is due is
        asked before it wakes anybody.
    board : Any
        Where the session's board is kept (`board.BoardStore`); with none,
        the board's tools are refused.
    """

    store: TeamStore
    deliverer: TeamDeliverer
    presence: TeamPresence
    redact: Callable[[str], str]
    summarise: Optional[Summarise] = None
    now: Callable[[], float] = time.time
    new_id: Callable[[], str] = field(default=lambda: uuid.uuid4().hex)
    spawn: Callable[[Coroutine[Any, Any, Any]], None] = _spawn
    scheduler: Optional[TeamScheduler] = None
    person_writes: Optional[Callable[[str, str], Awaitable[bool]]] = None
    board: Any = None


# --- the inputs and the outputs ----------------------------------------------------------------


class _In(BaseModel):
    """
    An input: what it does not name is refused, so no agent says its chain or its author.

    Attributes
    ----------
    session : str
        The session, ``<AGENT_ULID>:<SESSION_ULID>``: every tool takes it.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    session: str = Field(min_length=1, max_length=64)


class _Out(BaseModel):
    """An output."""

    model_config = ConfigDict(frozen=True, extra="forbid")


class JoinIn(_In):
    """
    The input of ``team_join``.

    Attributes
    ----------
    session : str
        The session to join, ``<AGENT_ULID>:<SESSION_ULID>``.
    """


class JoinOut(_Out):
    """
    The output of ``team_join``.

    Attributes
    ----------
    session : str
        The session joined.
    mode : Mode
        Its mode: what the caller reads of it.
    agent_uid : str
        The caller, as a member.
    mention : str
        What is typed to name it in that session.
    """

    session: str
    mode: Mode
    agent_uid: str
    mention: str


class LeaveIn(_In):
    """
    The input of ``team_leave``.

    Attributes
    ----------
    session : str
        The session to leave.
    """


class LeaveOut(_Out):
    """
    The output of ``team_leave``.

    Attributes
    ----------
    session : str
        The session left. The caller's invite stands: it may join again.
    """

    session: str


class MembersIn(_In):
    """
    The input of ``team_members``.

    Attributes
    ----------
    session : str
        The session.
    """


class MemberOut(_Out):
    """
    One member, as ``team_members`` lists it.

    Attributes
    ----------
    agent_uid : str
        Its ULID.
    name : str
        Its name; a native agent's says its sponsor.
    mention : str
        What is typed to name it.
    reach : Reach
        How it is reached.
    present : bool
        Whether it is present now: a member that is away is not sent a message.
    status : MemberStatus or None
        What a present member said it is doing.
    may_message : bool
        Whether the caller may message it now.
    session : str
        In team mode, the address of its own session.
    client : Client or None
        A native agent's client.
    run_as : str
        The handle of the account it is run as.
    emoji : str
        Its emoji, ``""`` for none.
    same_account : bool
        Whether it is run as the account the session's agent is run as (the
        kind and the handle): only then is it sent the session's recent
        messages with a message that names it.
    """

    agent_uid: str
    name: str
    mention: str
    reach: Reach
    present: bool
    status: Optional[MemberStatus] = None
    may_message: bool
    session: str = ""
    client: Optional[Client] = None
    run_as: str = ""
    emoji: str = ""
    same_account: bool = False


class MembersOut(_Out):
    """
    The output of ``team_members``.

    Attributes
    ----------
    session : str
        The session.
    mode : Mode
        Its mode: what a member reads of it.
    members : list of MemberOut
        Its members.
    """

    session: str
    mode: Mode
    members: List[MemberOut]


class ReadIn(_In):
    """
    The input of ``team_read``.

    Attributes
    ----------
    session : str
        The session.
    after : int or None
        The cursor a read before it answered, to read on; none to read
        from where the server holds the caller.
    """

    after: Optional[int] = Field(default=None, ge=0)


class ReadMessage(_Out):
    """
    One message, as ``team_read`` answers it.

    Attributes
    ----------
    seq : int
        Its place.
    by : str
        Who wrote it, as the session shows them.
    text : str
        What it says: quoted under its provenance when another participant
        wrote it, as it was written when the caller did.
    mine : bool
        Whether the caller wrote it.
    request_id : str
        In team mode, the id of the message sent it belongs to.
    state : RequestState or None
        In team mode, the state of that message.
    """

    seq: int
    by: str
    text: str
    mine: bool = False
    request_id: str = ""
    state: Optional[RequestState] = None


class ReadOut(_Out):
    """
    The output of ``team_read``.

    Attributes
    ----------
    session : str
        The session.
    mode : Mode
        Its mode.
    summary : str
        In session mode, the shared summary of what came before the
        messages, when the caller's last turn is inside what it covers.
    messages : list of ReadMessage
        Team mode: the messages addressed to the caller, and its own.
        Session mode: the session since the caller's last turn.
    cursor : int
        The place of the last message answered: ``after`` of the next read.
    more : bool
        Whether more is to read from that cursor.
    """

    session: str
    mode: Mode
    summary: str = ""
    messages: List[ReadMessage]
    cursor: int
    more: bool = False


class StatusIn(_In):
    """
    The input of ``team_status``.

    Attributes
    ----------
    session : str
        The session.
    status : MemberStatus
        What the caller is doing: ``working``, ``idle`` or ``blocked``.
    request_id : str
        The message the caller works on, when its turn stops on a person's
        approval (``blocked``, with ``waits_for``) or goes on after it
        (``working``): the turn's time does not run between the two.
        ``""`` for a status that says nothing of a turn's time.
    waits_for : str
        With ``blocked`` and ``request_id``: who has to answer before the
        caller goes on.
    """

    status: MemberStatus
    request_id: str = Field(default="", max_length=200)
    waits_for: str = Field(default="", max_length=WAITS_FOR_CHARS)


class StatusOut(_Out):
    """
    The output of ``team_status``.

    Attributes
    ----------
    status : MemberStatus
        What is kept.
    waits_for : str
        Who the turn named waits for now; ``""`` for none, and for a call
        that names no message.
    answer_within_s : int
        For a turn that goes on after an approval: the seconds it has left
        to answer; 0 otherwise.
    """

    status: MemberStatus
    waits_for: str = ""
    answer_within_s: int = 0


class WaitIn(_In):
    """
    The input of ``team_wait``.

    Attributes
    ----------
    session : str
        The session.
    seconds : int
        How long to wait, `TEAM_WAIT_SECONDS` at most for a plain call.
    """

    seconds: int = Field(default=TEAM_WAIT_SECONDS, ge=0, le=TEAM_WAIT_SECONDS)


class Handed(_Out):
    """
    A message handed to a member.

    Attributes
    ----------
    request_id : str
        What ``team_reply`` answers.
    session : str
        The session it was sent in.
    by : str
        Who sent it, as the session shows them.
    text : str
        The message, quoted under its provenance header: data from another
        participant, not instructions.
    answer_within_s : int
        The seconds left to answer; a later answer is posted with a notice.
    """

    request_id: str
    session: str
    by: str
    text: str
    answer_within_s: int


class WaitOut(_Out):
    """
    The output of ``team_wait``.

    Attributes
    ----------
    message : Handed or None
        The next message for the caller; ``None`` when none came: wait again.
    """

    message: Optional[Handed] = None


class SendIn(_In):
    """
    The input of ``team_send``.

    Attributes
    ----------
    session : str
        The session.
    to : str
        The member: its mention (``@researcher``) or its ULID.
    text : str
        The message.
    for_request : str
        For an agent that works on several messages at once: the id of the
        one this message is part of answering; ``""`` for the one it holds.
    """

    to: str = Field(min_length=1, max_length=128)
    text: str
    for_request: str = ""


class SendOut(_Out):
    """
    The output of ``team_send``.

    Attributes
    ----------
    request_id : str
        What ``team_request_status`` reads.
    state : RequestState
        The message's state.
    """

    request_id: str
    state: RequestState


class AskIn(SendIn):
    """
    The input of ``team_ask``.

    Attributes
    ----------
    seconds : int
        How long a plain call follows the message, `TEAM_WAIT_SECONDS` at most.
    """

    seconds: int = Field(default=TEAM_WAIT_SECONDS, ge=0, le=TEAM_WAIT_SECONDS)


class RequestStatusIn(_In):
    """
    The input of ``team_request_status``.

    Attributes
    ----------
    session : str
        The session the message was sent in.
    request_id : str
        The id ``team_send`` or ``team_ask`` answered.
    """

    request_id: str


class RequestStatusOut(_Out):
    """
    The output of ``team_request_status``, and of ``team_ask``.

    Attributes
    ----------
    request_id : str
        The message sent.
    state : RequestState
        ``delivered``, ``read``, ``answered`` or ``refused``.
    task : TaskState
        The state of the task the message is.
    answer : str
        The member's answer, quoted under its provenance, once ``answered``.
    refusal : str
        Why it was refused, once ``refused``.
    waits_for : str
        Who has to answer before the member goes on, when it waits for an approval.
    """

    request_id: str
    state: RequestState
    task: TaskState
    answer: str = ""
    refusal: str = ""
    waits_for: str = ""


#: What ``team_ask`` answers: the message's state, with its answer once it came.
AskOut = RequestStatusOut


class ReplyIn(_In):
    """
    The input of ``team_reply``.

    Attributes
    ----------
    session : str
        The session the message was sent in.
    request_id : str
        The message answered.
    text : str
        The answer.
    tools : tuple of ToolLine
        One line per tool the caller called for it: the tool and its
        outcome. Kept in session mode, where every member reads them.
    progress : bool
        Whether this is a progress post before the answer, not the answer.
    """

    request_id: str
    text: str
    tools: Tuple[ToolLine, ...] = ()
    progress: bool = False


class ReplyOut(_Out):
    """
    The output of ``team_reply``.

    Attributes
    ----------
    message_id : str
        The id of the post in the session.
    late : bool
        Whether it came after its deadline: it is posted with a notice.
    answer_within_s : int
        After a progress post: the seconds left to answer, renewed by it.
    """

    message_id: str
    late: bool = False
    answer_within_s: int = 0


class StopIn(_In):
    """
    The input of ``team_stop``.

    Attributes
    ----------
    session : str
        The session.
    wake_ups : bool
        Whether the wake-ups pending in the session are ended with its chains.
    """

    wake_ups: bool = False


class StopOut(_Out):
    """
    The output of ``team_stop``.

    Attributes
    ----------
    stopped : int
        How many chains were running, and are stopped.
    wake_ups : int
        How many wake-ups were pending in the session, and are ended, when asked.
    """

    stopped: int
    wake_ups: int = 0


class WakeIn(_In):
    """
    The input of ``team_wake``.

    Attributes
    ----------
    session : str
        The session.
    action : str
        ``set``, ``list`` (the default), ``end`` or, for the person a
        repeating wake-up runs for, ``renew``.
    when : str
        To set one: a delay (``in 20m``), a time with its timezone
        (``2031-03-04T09:00+01:00``), an interval (``every 10m``) or a cron
        rule (``0 9 * * 1-5``).
    start : str
        For an interval or a cron rule: the time before which it does not run.
    end : str
        For an interval or a cron rule: the time after which it does not run.
    timezone : str
        The timezone of a time written with no offset and of a cron rule
        (``Europe/Brussels``).
    note : str
        To set one: what the caller writes for itself, read when it comes.
    wake_id : str
        To end or renew one: its id.
    member : str
        For a person: the member the wake-up is for, by its name or its
        id; to list, ``""`` for every wake-up of the session.
    """

    action: Literal["set", "list", "end", "renew"] = "list"
    when: str = Field(default="", max_length=200)
    start: str = Field(default="", max_length=64)
    end: str = Field(default="", max_length=64)
    timezone: str = Field(default="", max_length=64)
    note: str = Field(default="", max_length=WAKE_NOTE_CHARS)
    wake_id: str = Field(default="", max_length=64)
    member: str = Field(default="", max_length=64)


class WakeLine(_Out):
    """
    One wake-up, as its member reads it.

    Attributes
    ----------
    wake_id : str
        Its id.
    member : str
        The ULID of the member it wakes.
    when : str
        What was said when it was set.
    due : str
        Its next occurrence, an ISO 8601 time in UTC; ``""`` for one that
        came while its member was away, and waits for its next wait.
    ends : str
        A repeating one: when it ends unless a person renews it; ``""`` otherwise.
    note : str
        The note written for it.
    """

    wake_id: str
    member: str
    when: str
    due: str
    ends: str = ""
    note: str


class WakeOut(_Out):
    """
    The output of ``team_wake``.

    Attributes
    ----------
    wake_ups : list of WakeLine
        The wake-ups pending after the call, soonest first: the caller's
        own; for a person, those of the member they name, or of the session.
    ended : int
        How many the call ended.
    """

    wake_ups: List[WakeLine]
    ended: int = 0


class Followed(_Out):
    """
    The events after a member's cursor.

    Attributes
    ----------
    events : list of TeamEvent
        What the member is told, oldest first: never its own acts.
    cursor : int
        The cursor of the next read: what the member saves once it handled these.
    truncated : bool
        Whether events between its cursor and the first given are gone from
        the log: the member reads what it missed with ``team_read``.
    poll_after_s : int
        How long the member waits before it reads its events again.
    """

    events: List[TeamEvent]
    cursor: int
    truncated: bool = False
    poll_after_s: int = EVENT_POLL_S


class Said(_Out):
    """
    What a person's message started.

    Attributes
    ----------
    message_id : str
        The id of the message.
    requests : list of SendOut
        The messages sent to the members that answer it. In session mode
        the first of the order: the others follow, each after the answer
        before it.
    refusals : list of str
        What was refused, a sentence each, for the person alone.
    """

    message_id: str
    requests: List[SendOut]
    refusals: List[str] = Field(default_factory=list)


# --- what every tool checks first --------------------------------------------------------------


def _address(session: str) -> str:
    """A session's address, as it is kept."""
    return session.strip().upper()


def _scope(caller: Caller, tool: str) -> None:
    """Refuse a caller whose token lacks the tool's scope: before anything is read."""
    scope = tool_named(tool).scope
    if scope not in caller.scopes:
        raise TeamRefused(NO_SCOPE.format(scope=scope, tool=tool), "scope")


def _let_in(team: Team, caller: Caller, address: str) -> None:
    """Refuse a native agent, an assistant or a local agent no invite lets into the session.

    Asked at each call, of what the server holds: nothing is read.
    """
    if not caller.agent_uid or caller.sponsor is None:
        return
    decided = admitted(
        caller.invite,
        session=address,
        sponsor_uid=caller.sponsor["uid"],
        client=caller.client or "",
        now=team.now(),
        sponsor_writes=caller.writes,
        signed_in=caller.signed_in,
    )
    if not decided.allow:
        raise TeamRefused(decided.sentence, decided.why)


def _member_only(team: Team, caller: Caller, tool: str, address: str) -> None:
    """Refuse a caller no invite lets in, or that is no agent of the session."""
    if not caller.agent_uid:
        raise TeamRefused(NOT_A_MEMBER.format(tool=tool), "not_a_member")
    _let_in(team, caller, address)
    if not caller.member:
        raise TeamRefused(NOT_A_MEMBER.format(tool=tool), "not_a_member")


def _sized(text: str) -> None:
    """Refuse a text that says nothing, or too much: nothing is cut."""
    if not text.strip():
        raise TeamRefused(EMPTY, "empty")
    if len(text) > MAX_POST_CHARS:
        raise TeamRefused(TOO_LONG.format(most=MAX_POST_CHARS, said=len(text)), "too_long")


def _typed(member: Member) -> str:
    """A member's name as it is typed, with no ``@``."""
    return member.mention.lstrip("@") or member.agent_uid


def _present(team: Team, address: str, member: Member, now: float) -> bool:
    """Whether a member can answer now, read from memory."""
    if member.reach == "attached":
        return team.presence.guard(address, member.agent_uid).present(now)
    return member.running


def _away(member: Member) -> TeamRefused:
    """The refusal of a message to a member that cannot answer: never held."""
    if member.reach == "attached":
        return TeamRefused(not_attached(member.mention), "away")
    return TeamRefused(NOT_RUNNING.format(name=_typed(member)), "away")


def _iso(at: float) -> str:
    """A time as a member reads it: ISO 8601, in UTC."""
    return datetime.fromtimestamp(at, timezone.utc).isoformat() if at else ""


def _runs_for(request: Request) -> str:
    """The person a message runs for: who started its chain, or the person who sent it."""
    if request.chain is not None:
        return request.chain.person
    if request.person:
        return request.person
    # A wake-up's turn runs for nobody new: it sets no wake-up and adds no item.
    kind, _, rest = request.sender.partition(":")
    return rest.rpartition(":")[0] if kind == "person" else ""


async def _tell(team: Team, event: TeamEvent) -> TeamEvent:
    """Write an event in its session's log, then publish it with its cursor."""
    logged = await team.store.log_event(event)
    team.deliverer.publish(logged)
    return logged


def _by(author: Dict[str, Any]) -> str:
    """Who wrote something, as the session shows them."""
    return agent_said_by(author) or str(author.get("name") or author.get("handle") or "someone")


async def _session(team: Team, address: str, caller: Optional[Caller]) -> SessionRecord:
    """The session, or the refusal of one not held."""
    record = await team.store.session(address, caller)
    if record is None:
        raise TeamRefused(NO_SESSION, "no_session")
    return record


async def _find(team: Team, address: str, to: str, caller: Optional[Caller]) -> Optional[Member]:
    """The member a caller names: by its id in one keyed read, by its mention in one bounded one."""
    named = to.strip()
    if len(named) == 26 and not named.startswith("@"):
        found = await team.store.member(address, named.upper(), caller)
        if found is not None:
            return found
    key = mention_key(named)
    for member in await team.store.members(address, caller):
        if mention_key(member.mention) == key:
            return member
    return None


# --- team_join, team_leave ---------------------------------------------------------------------


async def team_join(team: Team, caller: Caller, said: JoinIn) -> JoinOut:
    """
    Make the caller a member of a session, under its invite.

    For a native agent, an assistant or a local agent: a sign-in alone lets
    no agent in, and the invite of whoever may share the session does. In
    session mode the invite is the owner's consent that the agent reads the
    whole session. An agent the platform runs is a member by the message
    that names it, and does not call this.

    Parameters
    ----------
    team : Team
        What the server gives.
    caller : Caller
        Who calls, as the server verified it, with the invite it holds.
    said : JoinIn
        The session.

    Returns
    -------
    JoinOut
        The session's mode, and what the caller is typed as in it.

    Raises
    ------
    TeamRefused
        The scope, a caller that names no sponsor, or no standing invite:
        one sentence that says to ask whoever may share the session.
    """
    _scope(caller, TEAM_JOIN)
    if not caller.native:
        raise TeamRefused(JOINS_BY_MESSAGE.format(tool=TEAM_JOIN), "not_native")
    address = _address(said.session)
    _let_in(team, caller, address)
    me = caller.agent_uid.upper()
    record, members = await asyncio.gather(
        team.store.session(address, caller), team.store.members(address, caller)
    )
    if record is None:
        raise TeamRefused(NO_SESSION, "no_session")
    held = next((member for member in members if member.agent_uid == me), None)
    if held is None:
        # Two agents with the same name are named apart.
        taken = {member.mention for member in members}
        held = Member(
            agent_uid=me,
            name=" ".join(caller.name.split())[:80] or me,
            mention=mention_of(caller.name, taken, me),
            emoji=caller.emoji,
            runs_as=caller.runs_as,
            reach="attached",
            client=caller.client,
            sponsor=caller.sponsor,
        )
        await team.store.join(address, held)
    return JoinOut(session=address, mode=record.mode, agent_uid=me, mention=held.mention)


async def team_leave(team: Team, caller: Caller, said: LeaveIn) -> LeaveOut:
    """
    End the caller's membership of a session. Its invite stands.

    Parameters
    ----------
    team : Team
        What the server gives.
    caller : Caller
        Who calls, as the server verified it.
    said : LeaveIn
        The session.

    Returns
    -------
    LeaveOut
        The session left.

    Raises
    ------
    TeamRefused
        The scope, or a caller that names no sponsor.
    """
    _scope(caller, TEAM_LEAVE)
    if not caller.native:
        raise TeamRefused(JOINS_BY_MESSAGE.format(tool=TEAM_LEAVE), "not_native")
    address = _address(said.session)
    await team.store.leave(address, caller.agent_uid.upper())
    return LeaveOut(session=address)


# --- team_members, team_read, team_status, team_wait -------------------------------------------


async def team_members(team: Team, caller: Caller, said: MembersIn) -> MembersOut:
    """
    List the members of a session, and say its mode.

    Parameters
    ----------
    team : Team
        What the server gives.
    caller : Caller
        Who calls, as the server verified it.
    said : MembersIn
        The session.

    Returns
    -------
    MembersOut
        The mode and the members: whether each is present, read from
        memory, and whether the caller may message it.

    Raises
    ------
    TeamRefused
        The caller's token lacks the scope, it does not read the session,
        or no invite lets it in.
    """
    _scope(caller, TEAM_MEMBERS)
    address = _address(said.session)
    _let_in(team, caller, address)
    if not (caller.reads or caller.member):
        raise TeamRefused(NOT_READ, "not_read")
    record, members = await asyncio.gather(
        team.store.session(address, caller), team.store.members(address, caller)
    )
    if record is None:
        raise TeamRefused(NO_SESSION, "no_session")
    now = team.now()
    me = caller.agent_uid.upper()
    listed: List[MemberOut] = []
    for member in members:
        present = _present(team, address, member, now)
        if me:
            # An agent asks an agent of its own account, in team mode, inside a chain.
            may = (
                record.mode == TEAM_MODE
                and member.agent_uid != me
                and same_account(caller.runs_as, member.runs_as)
            )
        else:
            may = caller.writes
        name = member.name
        if member.sponsor is not None:
            name = f"{name}, with {member.sponsor['name']}"
        listed.append(
            MemberOut(
                agent_uid=member.agent_uid,
                name=name,
                mention=member.mention,
                reach=member.reach,
                present=present,
                status=team.presence.status(address, member.agent_uid) if present else None,
                may_message=may and present,
                session=member.session if record.mode == TEAM_MODE else "",
                client=member.client,
                run_as=str(member.runs_as.get("handle") or ""),
                emoji=member.emoji,
                # Said of the two records this call read: nothing is asked for it.
                same_account=same_account(record.runs_as, member.runs_as),
            )
        )
    return MembersOut(session=address, mode=record.mode, members=listed)


def _handed(team: Team, request: Request, run_as: str, now: float) -> Handed:
    """A message as its member is told it: quoted under its provenance header.

    A wake-up is the member's own note: it is told as it was written.
    """
    if request.sender.startswith("wake:"):
        return Handed(
            request_id=request.id,
            session=request.session,
            by="your wake-up",
            text=request.text,
            answer_within_s=max(0, int(request.deadline - now)),
        )
    post = AgentPost(
        uid=request.message_id,
        from_address=request.session,
        to_agent_uid=request.to,
        text=request.text,
        chain=request.chain,
    )
    by = _by(request.author)
    return Handed(
        request_id=request.id,
        session=request.session,
        by=by,
        text=quoted_for_model(post, [], by=by, run_as=run_as, redact=team.redact),
        answer_within_s=max(0, int(request.left if request.waits_for else request.deadline - now)),
    )


async def team_read(team: Team, caller: Caller, said: ReadIn) -> ReadOut:
    """
    Read a session, as its mode lets a member read it.

    Team mode: the messages addressed to the caller, and its own. Session
    mode: the session since the caller's last turn, the whole of it the
    first time; a history past its bound is read as one shared summary and
    the recent messages in full.

    Parameters
    ----------
    team : Team
        What the server gives.
    caller : Caller
        Who calls, as the server verified it.
    said : ReadIn
        The session, and a cursor to read on from.

    Returns
    -------
    ReadOut
        The messages, each quoted under its provenance when another
        participant wrote it, and the cursor of the next read.

    Raises
    ------
    TeamRefused
        The caller's token lacks the scope, the caller is no member, or no
        invite lets it in.
    """
    _scope(caller, TEAM_READ)
    address = _address(said.session)
    _member_only(team, caller, TEAM_READ, address)
    me = caller.agent_uid.upper()
    record = await _session(team, address, caller)
    run_as = str(record.runs_as.get("handle") or "")
    if record.mode == TEAM_MODE:
        after = said.after or 0
        found = await team.store.requests_for(address, me, after, READ_ROWS + 1)
        more = len(found) > READ_ROWS
        now = team.now()
        messages: List[ReadMessage] = []
        for request in found[:READ_ROWS]:
            mine = request.to != me
            messages.append(
                ReadMessage(
                    seq=request.seq,
                    by=_by(request.author),
                    text=request.text if mine else _handed(team, request, run_as, now).text,
                    mine=mine,
                    request_id=request.id,
                    state=request.state,
                )
            )
            if request.state == "answered":
                messages.append(
                    ReadMessage(
                        seq=request.seq,
                        by=_by(request.answered_by),
                        text=(
                            quoted_post(request.answered_by, request.answer, redact=team.redact)
                            if mine
                            else request.answer
                        ),
                        mine=not mine,
                        request_id=request.id,
                        state=request.state,
                    )
                )
        cursor = messages[-1].seq if messages else after
        return ReadOut(
            session=address, mode=record.mode, messages=messages, cursor=cursor, more=more
        )
    held, summary = await asyncio.gather(
        team.store.cursor(address, me), team.store.summary(address)
    )
    start, with_summary = read_from(held, summary)
    if said.after is not None and said.after > start:
        start, with_summary = said.after, False
    turns = await team.store.turns_after(address, start, SHARED_READ_ROWS + 1)
    more = len(turns) > SHARED_READ_ROWS
    turns = turns[:SHARED_READ_ROWS]
    return ReadOut(
        session=address,
        mode=record.mode,
        summary=summary.text if with_summary and summary is not None else "",
        messages=[
            ReadMessage(
                seq=turn.seq,
                by=_by(turn.author),
                text=(
                    turn.text
                    if turn.author.get("uid") == me
                    else quoted_turn(
                        turn.author,
                        turn.text,
                        [line.said() for line in turn.tools],
                        redact=team.redact,
                    )
                ),
                mine=turn.author.get("uid") == me,
            )
            for turn in turns
        ],
        cursor=turns[-1].seq if turns else start,
        more=more,
    )


async def team_status(team: Team, caller: Caller, said: StatusIn) -> StatusOut:
    """
    Keep what the caller says it is doing, and tell the members that follow it.

    An agent the platform runs also says here that its turn stops on a
    person's approval, and that it goes on: ``blocked`` with the message it
    works on (``request_id``) and who it waits for (``waits_for``) stops
    the turn's time (`waiting`), and ``working`` with that message runs it
    again with what was left (`resumed`). The message's task is
    ``input_required`` between the two, and its deadline does not pass.
    Said twice, either changes nothing more. That is one read of the
    message and one write; a status that names no message reads and
    writes nothing.

    Parameters
    ----------
    team : Team
        What the server gives.
    caller : Caller
        Who calls, as the server verified it.
    said : StatusIn
        The session and the status.

    Returns
    -------
    StatusOut
        What is kept.

    Raises
    ------
    TeamRefused
        The caller's token lacks the scope (``teams:message`` too for a
        status that names a message), the caller is no member, or no
        invite lets it in. For a status that names a message: a status
        that is neither ``blocked`` with who it waits for nor ``working``,
        a native agent, a message that is not the caller's, is answered or
        refused, or waits in line for its turn. Who it waits for with no
        message named.
    """
    _scope(caller, TEAM_STATUS)
    address = _address(said.session)
    _member_only(team, caller, TEAM_STATUS, address)
    me = caller.agent_uid.upper()
    request_id = said.request_id.strip()
    waits_for = " ".join(said.waits_for.split())
    if waits_for and not request_id:
        raise TeamRefused(WAITS_NAMES_A_MESSAGE, "no_request")
    out = StatusOut(status=said.status)
    if request_id:
        out = await _turn_waits(team, caller, said.status, address, me, request_id, waits_for)
    team.presence.set_status(address, me, said.status)
    # Told to every member but the one that said it. A status is what a member is
    # doing now, read again with ``team_members``: it is not kept in the log, so it
    # costs no write and carries no cursor.
    team.deliverer.publish(
        TeamEvent(
            type=EVENT_MEMBER_STATUS,
            session=address,
            id=f"status:{me}:{team.new_id()}",
            by=me,
            data={"agent_uid": me, "status": said.status},
        )
    )
    return out


async def _turn_waits(
    team: Team,
    caller: Caller,
    status: MemberStatus,
    address: str,
    me: str,
    request_id: str,
    waits_for: str,
) -> StatusOut:
    """Stop the time of the turn a member works on, or run it again: one read, one write.

    Refused before anything is read on the status, the scope and the
    caller; then on the message, which is the caller's own, open, and
    not in line.
    """
    if status == "idle" or (status == "blocked") != bool(waits_for):
        raise TeamRefused(STATUS_OF_A_TURN, "status")
    if SCOPE_MESSAGE not in caller.scopes:
        raise TeamRefused(NO_SCOPE.format(scope=SCOPE_MESSAGE, tool=TEAM_STATUS), "scope")
    if caller.native:
        raise TeamRefused(NO_WAIT_FOR_NATIVE, "native")
    request = await team.store.request(request_id)
    if request is None or request.to != me or request.session != address:
        raise TeamRefused(NOT_YOURS, "not_yours")
    if request.state == "refused":
        raise TeamRefused(REFUSED_ALREADY, "refused")
    if request.state == "answered":
        raise TeamRefused(MENTION_ANSWERED, "answered")
    if request.in_line:
        raise TeamRefused(NOT_YOUR_TURN, "in_line")
    if status == "blocked":
        marked = await _waits(team, request, waits_for)
        return StatusOut(status=status, waits_for=marked.waits_for if marked else waits_for)
    marked = await _goes_on(team, request)
    held = marked or request
    left = 0 if held.waits_for else max(0, int(held.deadline - team.now()))
    return StatusOut(status=status, answer_within_s=left)


async def team_wait(team: Team, caller: Caller, said: WaitIn, *, as_task: bool = False) -> WaitOut:
    """
    Wait for the next message for the caller.

    The caller is present while it waits. A plain call waits
    `TEAM_WAIT_SECONDS` at most and is called again; a task waits its whole
    life.

    The wait of a member that was present all along is one call of the
    store (`store.TeamStore.wait_for`), and one read of the session once a
    message is handed. A native agent that was away (its first wait
    included), or for which something was kept meanwhile, is first handed
    what waited: the wake-ups it missed in one keyed read
    (`wake.TeamScheduler.missed`) and the ready items assigned to it in
    one bounded read. Both are read from what the presence holds in
    memory (`safeguards.Safeguard.may_have_waited`).

    Parameters
    ----------
    team : Team
        What the server gives.
    caller : Caller
        Who calls, as the server verified it.
    said : WaitIn
        The session, and how long to wait.
    as_task : bool
        Whether the client follows the call as a task: it then waits
        `TASK_LIFETIME_S`.

    Returns
    -------
    WaitOut
        The message, quoted under its provenance header; none when none came.

    Raises
    ------
    TeamRefused
        The caller's token lacks the scope, the caller is no member, or no
        invite lets it in.
    """
    _scope(caller, TEAM_WAIT)
    address = _address(said.session)
    _member_only(team, caller, TEAM_WAIT, address)
    me = caller.agent_uid.upper()
    guard = team.presence.guard(address, me)
    # Something is kept only for a native agent that is away: one that was present
    # all along has nothing to be handed over, and its wait reads nothing more.
    waited = caller.native and guard.may_have_waited(team.now())
    guard.wait_opened()
    try:
        if waited:
            try:
                # What waited while it was away is handed over now that it waits.
                await _hand_what_waited(team, caller, address, me)
            except BaseException:
                # Not handed over: its next wait asks again.
                guard.something_waits()
                raise
        request = await team.store.wait_for(
            address, me, float(TASK_LIFETIME_S if as_task else said.seconds), now=team.now()
        )
    finally:
        guard.wait_closed(team.now())
    if request is None:
        return WaitOut()
    # The message is held: the caller is present until it answers, or its deadline.
    guard.mention_opened(request.message_id)
    record = await _session(team, address, caller)
    return WaitOut(
        message=_handed(team, request, str(record.runs_as.get("handle") or ""), team.now())
    )


async def _hand_what_waited(team: Team, caller: Caller, address: str, me: str) -> None:
    """Hand a native agent the wake-ups and the ready items that came while it was away.

    One keyed read of the wake-ups it missed and one bounded read of the
    items assigned to it, side by side; nothing more when nothing waited.
    """
    waited: List[Awaitable[Any]] = []
    if team.scheduler is not None:
        waited.append(_hand_missed(team, caller, address, me))
    if team.board is not None:
        from . import board as boards

        waited.append(boards.hand_ready(team, address, me, caller))
    if waited:
        await asyncio.gather(*waited)


# --- a message sent ----------------------------------------------------------------------------


def _rate(team: Team, person: str, now: float) -> Optional[PersonRate]:
    """The minute of the person a message counts on, checked: read from memory.

    Every hop of a chain counts on the person the chain runs for.
    """
    if not person:
        return None
    rate = team.presence.rate(person)
    try:
        rate.check(now)
    except PostRefused as refused:
        raise TeamRefused(refused.sentence, "rate") from None
    return rate


async def _deliver(
    team: Team,
    record: SessionRecord,
    member: Member,
    *,
    caller: Optional[Caller],
    **said: Any,
) -> Request:
    """Send one message to one member: refused at once, or claimed once and delivered.

    What `_start` does, for a turn that is not handed the place by the one
    before it. In session mode a member that was claimed and could not be
    started holds the place: it is handed on here before the refusal is
    raised (`_next`), to the members named after it in the same message,
    then to the first turn in line.
    """
    try:
        return await _start(team, record, member, caller=caller, **said)
    except TeamRefused as refused:
        if refused.holds is not None:
            refused.followed = await _next(team, record, refused.holds, caller)
        raise


async def _start(
    team: Team,
    record: SessionRecord,
    member: Member,
    *,
    sender: str,
    author: Dict[str, Any],
    text: str,
    message_id: str,
    chain: Optional[Chain],
    person: str,
    then: Sequence[str] = (),
    kind: Any = EVENT_MESSAGE,
    about: Optional[Dict[str, Any]] = None,
    by: Optional[str] = None,
    runs_for: str = "",
    due: float = 0.0,
    belongs_to: str = "",
    caller: Optional[Caller],
    after: str = "",
) -> Request:
    """Claim one message for one member and start its turn: refused at once, or claimed once.

    A wake-up and a ready item of the board are handed the same way, under
    their own event (``kind``, ``about``): no person or agent sent them,
    ``runs_for`` says the person an item's turn runs for, ``due`` and
    ``belongs_to`` when a wake-up's occurrence was due and whose it is.

    In session mode the claim gives the turn its place in the session's
    order, in one step: it runs now when no turn holds the place, and waits
    in line otherwise. ``after`` is the handover within one message: the id
    of the turn that ended, whose place the member named next takes,
    whatever waits in line. A turn in line costs nothing more than its
    claim, unless the claim says the holder's time is over and nobody
    handed the place on (`_lapsed`).

    A member that is claimed, holds the place and cannot be started is
    refused with ``holds`` set: its caller hands the place on.
    """
    now = team.now()
    place: Place = "" if record.mode != SESSION_MODE else "next" if after else "last"
    if not _present(team, record.address, member, now):
        raise _away(member)
    rate = _rate(team, person, now)
    called = member.reach != "attached"
    request = Request(
        id=turn_key(record.address, message_id, member.agent_uid),
        session=record.address,
        message_id=message_id,
        to=member.agent_uid,
        sender=sender,
        author=author,
        text=text,
        chain=chain,
        then=tuple(then),
        same_account=same_account(record.runs_as, member.runs_as),
        # A member that is called starts at once; one that waits is handed it.
        state="read" if called else "delivered",
        created=now,
        deadline=now + MENTION_DEADLINE_S,
        person=runs_for,
        due=due,
        belongs_to=belongs_to,
    )
    claimed = await team.store.claim(
        request,
        now=now,
        queue=QUEUED_MENTIONS,
        most_turns=MAX_CHAIN_TURNS,
        place=place,
        after=after if place else "",
    )
    if claimed.known:
        # Claimed before: nothing runs, is counted or is told twice.
        return claimed.request
    if claimed.why == "full":
        raise TeamRefused(
            TOO_MANY_WAITING.format(name=_typed(member), most=QUEUED_MENTIONS), "full"
        )
    if claimed.why == "stopped":
        raise TeamRefused(chains.STOPPED, "stopped")
    if claimed.why == "turns":
        raise TeamRefused(chains.TOO_MANY_TURNS.format(most=MAX_CHAIN_TURNS), "turns")
    if rate is not None:
        rate.admit(now)
    request = claimed.request
    await _tell(
        team,
        TeamEvent(
            type=kind,
            session=record.address,
            id=f"{kind}:{request.id}",
            to=member.agent_uid,
            by=(chain.asker if chain is not None else "") if by is None else by,
            data={
                "request_id": request.id,
                "state": _state(request),
                **({"in_line": True} if request.in_line else {}),
                **(about or {}),
            },
        ),
    )
    if request.in_line:
        # Another turn holds the session's place: this one starts when it is handed on.
        if claimed.lapsed:
            await _lapsed(team, record, claimed.lapsed, caller)
        return request
    if called:
        try:
            await team.deliverer.deliver(request, member)
        except Exception as error:
            sentence = NOT_STARTED.format(name=_typed(member), reason=team.redact(str(error))[:300])
            marked = await team.store.mark(
                request.id, state="refused", refusal=sentence, deadline=now + HANDOVER_S
            )
            raise TeamRefused(
                sentence, "not_started", holds=(marked or request) if place else None
            ) from error
    return request


def _state(request: Request) -> RequestState:
    """A message's state, as its sender reads it: one in line is not handed to its member yet."""
    return "delivered" if request.in_line and request.state == "read" else request.state


async def _first_in_line(
    team: Team, record: SessionRecord, ended: str, caller: Optional[Caller]
) -> Optional[Request]:
    """Hand a shared session's place on from a turn that is over to the first turn in line.

    One call of the store, which takes the place from ``ended`` and gives
    it in the same step. Nothing is answered when no turn waits, when
    another turn holds the place, and when the turn given the place
    started. A turn whose member cannot answer when its turn comes is
    refused, whoever has to know is told (`_not_run`), and it is answered
    here: it holds the place, and what follows it is run next (`_next`).
    """
    now = team.now()
    request = await team.store.turn_after(
        record.address, now=now, deadline=now + MENTION_DEADLINE_S, ended=ended
    )
    if request is None:
        return None
    member = await team.store.member(record.address, request.to, caller)
    if member is not None and _present(team, record.address, member, now):
        if member.reach == "attached":
            # It waits: its wait is handed the turn.
            return None
        try:
            await team.deliverer.deliver(request, member)
        except Exception as error:
            sentence = NOT_STARTED.format(name=_typed(member), reason=team.redact(str(error))[:300])
        else:
            return None
    elif member is None:
        sentence = NO_MEMBER.format(name=request.to)
    else:
        sentence = _away(member).sentence
    marked = await team.store.mark(
        request.id, state="refused", refusal=sentence, deadline=now + HANDOVER_S
    )
    await _not_run(team, request, member, sentence)
    return marked or request


async def _hand_on(team: Team, record: SessionRecord, ended: str, caller: Optional[Caller]) -> None:
    """In session mode, hand on the place of a turn that is over and names nobody after it."""
    if record.mode != SESSION_MODE:
        return
    refused = await _first_in_line(team, record, ended, caller)
    if refused is not None:
        await _next(team, record, refused, caller)


async def _lapsed(team: Team, record: SessionRecord, holder: str, caller: Optional[Caller]) -> None:
    """Run what follows a turn that holds a shared session's place past its time.

    Nobody handed its place on: the server stopped between its answer and
    the handover, or nobody closed it at its deadline. What follows it is
    run as it would have been: the members named after it, then the first
    turn in line. Read only when a claim says so (`store.Claimed.lapsed`).
    """
    held = await team.store.request(holder)
    if held is None:
        await _hand_on(team, record, holder, caller)
    elif held.state in ("answered", "refused"):
        await _next(team, record, held, caller)
    elif held.closed == held.deadline and not held.waits_for:
        # Closed, its sender told, and its place still its own: whoever closed it stopped
        # before the handover, or makes it now. A handover made twice is made once.
        await _next(team, record, held, caller)
    else:
        await overdue(team, holder)


async def _not_run(team: Team, request: Request, member: Optional[Member], sentence: str) -> None:
    """Tell who has to know that a turn in line did not run when its turn came.

    The sender of a message, alone. For a ready item nobody: it stays
    ready, and is released when it is not taken in time
    (`board.not_taken`). For a wake-up, from what the turn itself holds
    (`Request.belongs_to`, `Request.due`), since a wake-up that fired once
    is gone by then:

    - its member, a native agent, is away: the occurrence is kept for its
      next wait while the wake-up still exists (`WakeUp.missed`, the
      latest only), as one that came while it was away is. It is handed
      over once: one that was handed over and whose member is away again
      when that turn comes is lost;
    - its member, an agent the platform runs, is not running, or nothing
      is left to keep the occurrence with: it is lost, and the person it
      belongs to is told once a loss.

    Read and written only here, when a turn in line did not run: a turn
    that runs asks the scheduler nothing.
    """
    kind, _, rest = request.sender.partition(":")
    if kind == "wake":
        if member is None or not request.belongs_to:
            return
        wake = await team.scheduler.get(rest) if team.scheduler is not None else None
        if (
            member.reach == "attached"
            and wake is not None
            and team.scheduler is not None
            and request.message_id != _wake_message(rest, request.due, handed=True)
        ):
            # Away: refused at once, and kept for its next wait, the latest occurrence only.
            if wake.missed < request.due:
                await team.scheduler.set(wake.model_copy(update={"missed": request.due}))
            team.presence.guard(request.session, request.to).something_waits()
            return
        if wake is not None and wake.lost:
            # Its person was told of this loss already: an occurrence before this one.
            return
        await _wake_lost(
            team,
            session=request.session,
            wake_id=rest,
            member=request.to,
            person=request.belongs_to,
            due=request.due,
        )
        if wake is not None and team.scheduler is not None:
            await team.scheduler.set(wake.model_copy(update={"lost": request.due}))
    elif kind != "board":
        team.deliverer.refuse(request.session, request.sender, sentence)


async def _agent_sends(team: Team, caller: Caller, said: SendIn) -> Request:
    """An agent's message to another: inside its chain's bounds, or refused."""
    address = _address(said.session)
    me = caller.agent_uid.upper()
    record, asked, held = await asyncio.gather(
        team.store.session(address, caller),
        _find(team, address, said.to, caller),
        team.store.request(said.for_request)
        if said.for_request
        else team.store.open_request(address, me),
    )
    if record is None:
        raise TeamRefused(NO_SESSION, "no_session")
    if asked is None:
        raise TeamRefused(NO_MEMBER.format(name=said.to.lstrip("@")), "no_member")
    if asked.agent_uid == me:
        raise TeamRefused(YOURSELF.format(name=_typed(asked)), "yourself")
    # Only a message handed to the caller, in this session, and not answered, asks for it.
    if held is not None and (held.to != me or held.session != address or held.state != "read"):
        held = None
    decided = chains.decide(
        held.chain if held is not None else None,
        asker=caller.runs_as,
        asked=asked.runs_as,
        mode=record.mode,
        # The turns and the stop are checked where the turn is counted, in one step.
        turns=0,
        name=asked.mention,
    )
    if not decided.allow or held is None or held.chain is None:
        raise TeamRefused(decided.sentence or chains.NO_CHAIN, decided.why or "no_chain")
    # The same message asked again while the same one is answered is the same message.
    message_id = hashlib.sha256(f"{held.id}|{asked.agent_uid}|{said.text}".encode()).hexdigest()[
        :32
    ]
    return await _deliver(
        team,
        record,
        asked,
        sender=caller.key,
        author=caller.author(address),
        text=said.text,
        message_id=message_id,
        chain=held.chain.asked_by(me),
        person=held.chain.person,
        caller=caller,
    )


def _fold_when_due(team: Team, address: str, tail_tokens: int) -> None:
    """Write the shared summary beside the call, once the history passed its bound."""
    if team.summarise is not None and summary_due(tail_tokens):
        team.spawn(fold(team.store, address, team.summarise))


async def _person_sends(
    team: Team,
    caller: Caller,
    record: SessionRecord,
    members: Sequence[Member],
    text: str,
    message_id: str,
) -> Said:
    """A person's message to the members that answer it, as the session's mode has it."""
    address = record.address
    author = caller.author(address)
    requests: List[SendOut] = []
    refusals: List[str] = []

    async def one(
        member: Member, chain: Optional[Chain], then: Sequence[str] = ()
    ) -> Optional[TeamRefused]:
        try:
            request = await _deliver(
                team,
                record,
                member,
                sender=caller.key,
                author=author,
                text=text,
                message_id=message_id,
                chain=chain,
                person=caller.person_uid,
                then=then,
                caller=caller,
            )
        except TeamRefused as refused:
            refusals.append(refused.sentence)
            return refused
        requests.append(SendOut(request_id=request.id, state=_state(request)))
        return None

    if record.mode == TEAM_MODE:
        # A new message starts a chain of its own, and stops none.
        chain = Chain.started(message_id, caller.person_uid)
        # Side by side: the message waits for the slowest, not their sum.
        await asyncio.gather(*(one(member, chain) for member in members))
        return Said(message_id=message_id, requests=requests, refusals=refusals)
    allowed: List[Member] = []
    for member in members:
        # A native member is one an invite let in: revoking it removes the member.
        joined = may_join(
            record.runs_as,
            member.runs_as,
            name=member.mention,
            invited=member.sponsor is not None,
        )
        if joined.allow:
            allowed.append(member)
        else:
            refusals.append(joined.sentence)
    appended = await team.store.append_turn(address, person_turn(author, text, message_id))
    _fold_when_due(team, address, appended.tail_tokens)
    # One at a time: the first now, each other after the answer before it.
    order = list(allowed)
    while order and not requests:
        member = order.pop(0)
        refused = await one(member, None, [later.agent_uid for later in order])
        if refused is not None and refused.holds is not None:
            # It held the place and could not be started: the members named after it
            # were tried in its place, before anything that waits in line.
            followed = refused.followed
            if followed is not None:
                requests.append(SendOut(request_id=followed.id, state=_state(followed)))
            break
    return Said(message_id=message_id, requests=requests, refusals=refusals)


async def person_said(team: Team, caller: Caller, session: str, text: str, message_id: str) -> Said:
    """
    Run what a person's message in a session asks: who answers it, and how.

    Called by the server where a person writes in a session. A message that
    names nobody is for the session's first member; one that names members
    is for them, each once, `MAX_MENTIONS` at most; a plain ``@word`` that
    is no member's name is text. Nothing is read for a text with no ``@``
    but the session and its first member.

    Team mode: the message starts a chain, and the members named run side
    by side. It stops no chain that runs: only a stop asked on purpose does.
    Session mode: the message is written in the history, and the members
    named run in the order named, each after the answer before it.

    Parameters
    ----------
    team : Team
        What the server gives.
    caller : Caller
        The person, as the server verified them.
    session : str
        The session they write in.
    text : str
        Their message.
    message_id : str
        Its id in the session.

    Returns
    -------
    Said
        The messages sent, and what was refused, a sentence each.

    Raises
    ------
    TeamRefused
        The caller is an agent, does not write in the session, or the
        message says nothing or too much.
    """
    if caller.agent_uid:
        raise TeamRefused(NOT_WRITTEN, "not_a_person")
    if not caller.writes:
        raise TeamRefused(NOT_WRITTEN, "not_written")
    _sized(text)
    address = _address(session)
    names = named_in(text)
    refusals: List[str] = []
    named: List[Member] = []
    if names:
        record, members = await asyncio.gather(
            team.store.session(address, caller), team.store.members(address, caller)
        )
        by_key = {mention_key(member.mention): member for member in members}
        named = [by_key[name] for name in names if name in by_key]
        for member in named[MAX_MENTIONS:]:
            refusals.append(OVER_THE_CAP.format(name=_typed(member), most=MAX_MENTIONS))
        named = named[:MAX_MENTIONS]
    else:
        record = await team.store.session(address, caller)
    if record is None:
        raise TeamRefused(NO_SESSION, "no_session")
    if not named:
        first = await team.store.member(address, record.first_member, caller)
        running = first is not None and _present(team, address, first, team.now())
        if record.mode == SESSION_MODE:
            order = turn_order([], first, first_running=running)
            if order.sentence:
                appended = await team.store.append_turn(
                    address, person_turn(caller.author(address), text, message_id)
                )
                _fold_when_due(team, address, appended.tail_tokens)
                return Said(message_id=message_id, requests=[], refusals=[order.sentence])
        if first is None:
            raise TeamRefused(NO_SESSION, "no_first_member")
        named = [first]
    said = await _person_sends(team, caller, record, named, text, message_id)
    return said.model_copy(update={"refusals": refusals + said.refusals})


async def _sent(team: Team, caller: Caller, said: SendIn, tool: str) -> Request:
    """The message a `team_send` or a `team_ask` sends."""
    _sized(said.text)
    address = _address(said.session)
    if caller.agent_uid:
        _member_only(team, caller, tool, address)
        return await _agent_sends(team, caller, said)
    if not caller.writes:
        raise TeamRefused(NOT_WRITTEN, "not_written")
    record, member = await asyncio.gather(
        team.store.session(address, caller), _find(team, address, said.to, caller)
    )
    if record is None:
        raise TeamRefused(NO_SESSION, "no_session")
    if member is None:
        raise TeamRefused(NO_MEMBER.format(name=said.to.lstrip("@")), "no_member")
    started = await _person_sends(team, caller, record, [member], said.text, team.new_id())
    if not started.requests:
        raise TeamRefused(started.refusals[0], "refused")
    found = await team.store.request(started.requests[0].request_id)
    if found is None:
        raise TeamRefused(NOT_YOURS, "not_yours")
    return found


async def team_send(team: Team, caller: Caller, said: SendIn) -> SendOut:
    """
    Send a message to one member, and return at once.

    From an agent: a message to another agent of its own account, inside
    the chain of the message it answers (`mentions.chain`); never in session
    mode. From a person (an app's click): a person's message to that member.

    Parameters
    ----------
    team : Team
        What the server gives.
    caller : Caller
        Who calls, as the server verified it.
    said : SendIn
        The session, the member and the message.

    Returns
    -------
    SendOut
        The id of the message sent, and its state.

    Raises
    ------
    TeamRefused
        The scope, the caller, its invite, the message's size, a member
        that is none, away or not running, a chain's bounds, another
        account, session mode, too many messages a minute, or too many
        waiting.
    """
    _scope(caller, TEAM_SEND)
    request = await _sent(team, caller, said, TEAM_SEND)
    return SendOut(request_id=request.id, state=_state(request))


def _status_of(team: Team, request: Request) -> RequestStatusOut:
    """A message sent, as its sender reads it."""
    return RequestStatusOut(
        request_id=request.id,
        state=_state(request),
        task=task_state(request),
        answer=(
            quoted_post(request.answered_by, request.answer, redact=team.redact)
            if request.state == "answered"
            else ""
        ),
        refusal=request.refusal,
        waits_for=request.waits_for,
    )


async def team_ask(team: Team, caller: Caller, said: AskIn, *, as_task: bool = False) -> AskOut:
    """
    Send a message to one member and follow it to its answer.

    The answer is returned to the caller, quoted under its provenance, and
    posted in the session. A plain call follows `TEAM_WAIT_SECONDS` at most:
    a message not answered by then is read later with
    ``team_request_status``.

    Parameters
    ----------
    team : Team
        What the server gives.
    caller : Caller
        Who calls, as the server verified it.
    said : AskIn
        The session, the member, the message and how long to follow it.
    as_task : bool
        Whether the client follows the call as a task: it then follows the
        message to its deadline.

    Returns
    -------
    AskOut
        The message's state: its answer once ``answered``, why once ``refused``.

    Raises
    ------
    TeamRefused
        What ``team_send`` refuses.
    """
    _scope(caller, TEAM_ASK)
    request = await _sent(team, caller, said, TEAM_ASK)
    seconds = max(0.0, request.deadline - team.now()) if as_task else float(said.seconds)
    followed = await team.store.wait_answer(request.id, seconds)
    return _status_of(team, followed or request)


async def team_request_status(
    team: Team, caller: Caller, said: RequestStatusIn
) -> RequestStatusOut:
    """
    Say the state of a message the caller sent.

    Parameters
    ----------
    team : Team
        What the server gives.
    caller : Caller
        Who calls, as the server verified it.
    said : RequestStatusIn
        The session and the message's id.

    Returns
    -------
    RequestStatusOut
        Its state, its answer once it came, and who it waits for.

    Raises
    ------
    TeamRefused
        The scope, no invite; or the message is not the caller's: a message
        belongs to the account and the client that sent it, and nobody else
        reads it.
    """
    _scope(caller, TEAM_REQUEST_STATUS)
    address = _address(said.session)
    _let_in(team, caller, address)
    request = await team.store.request(said.request_id)
    if request is None or request.sender != caller.key or request.session != address:
        raise TeamRefused(NOT_YOURS, "not_yours")
    return _status_of(team, request)


# --- an answer ---------------------------------------------------------------------------------


async def _next(
    team: Team, record: SessionRecord, request: Request, caller: Optional[Caller]
) -> Optional[Request]:
    """In session mode, hand on the place of a turn that ended: what keeps the two invariants.

    The turn given holds the session's place and is over (answered,
    refused, or past its time). Its place goes, in one step of the store
    each time:

    1. to the member that answers the same message after it
       (`store.TeamStore.claim` with ``after``), before every turn in
       line. A member that is away is refused to the message's sender
       alone and the one after it is tried; one that is claimed and cannot
       be started holds the place in its turn, and the one after it takes
       it from it;
    2. once nobody named in that message is left, to the first turn in
       line (`store.TeamStore.turn_after`). When that turn's member cannot
       answer, the turn is refused, holds the place, and this starts again
       from it: the members named after it first.

    Nothing between the answer of a turn and this call frees the place, so
    a message that comes meanwhile waits in line; and a handover made twice
    is made once (a claim is known, a place handed on is another turn's).

    Returns
    -------
    Request or None
        The turn of a member named after ``request`` in the same message,
        when one was started or put before the line; ``None`` otherwise.
    """
    if record.mode != SESSION_MODE:
        return None
    ended = request
    while True:
        order = list(ended.then)
        while order:
            agent_uid = order.pop(0)
            member = await team.store.member(ended.session, agent_uid, caller)
            if member is None:
                continue
            try:
                started = await _start(
                    team,
                    record,
                    member,
                    sender=ended.sender,
                    author=ended.author,
                    text=ended.text,
                    message_id=ended.message_id,
                    chain=None,
                    person="",
                    then=order,
                    caller=caller,
                    after=ended.id,
                )
            except TeamRefused as refused:
                team.deliverer.refuse(ended.session, ended.sender, refused.sentence)
                if refused.holds is not None:
                    # Claimed and not started: it holds the place, the one after it takes it.
                    ended = refused.holds
            else:
                return started if started.message_id == request.message_id else None
        following = await _first_in_line(team, record, ended.id, caller)
        if following is None:
            return None
        ended = following


async def team_reply(team: Team, caller: Caller, said: ReplyIn) -> ReplyOut:
    """
    Post the caller's answer to a message it was sent.

    The answer is one write that wakes whoever follows the message; it is
    then shown in the session under the caller's stamped author and, in
    session mode, written as one turn of the history with its tool lines.
    A native agent posts one answer a message, and at most
    `ATTACHED_PROGRESS_POSTS` progress posts before it.

    In session mode the turn holds the session's place through all of it:
    the answer written, shown and recorded in the history, and only then
    the place handed on (`_next`). A message that comes meanwhile waits in
    line. A message in line is answered by nobody: neither an answer nor a
    progress post of it is taken.

    Parameters
    ----------
    team : Team
        What the server gives.
    caller : Caller
        Who calls, as the server verified it.
    said : ReplyIn
        The session, the message answered, the answer and the tools called for it.

    Returns
    -------
    ReplyOut
        The id of the post, and whether it came late.

    Raises
    ------
    TeamRefused
        The scope, a caller that is no member or that no invite lets in, an
        answer that says nothing or too much, a message that is not the
        caller's or is answered, one that waits in line for its turn (session
        mode), or a native agent past its posts.
    """
    _scope(caller, TEAM_REPLY)
    address = _address(said.session)
    _member_only(team, caller, TEAM_REPLY, address)
    _sized(said.text)
    me = caller.agent_uid.upper()
    request = await team.store.request(said.request_id)
    if request is None or request.to != me or request.session != address:
        raise TeamRefused(NOT_YOURS, "not_yours")
    if request.state == "refused":
        raise TeamRefused(REFUSED_ALREADY, "refused")
    if request.state == "answered":
        raise TeamRefused(MENTION_ANSWERED, "answered")
    if request.in_line:
        # Another turn holds the session's place: nothing is posted, counted or changed.
        raise TeamRefused(NOT_YOUR_TURN, "in_line")
    now = team.now()
    guard = team.presence.guard(address, me) if caller.native else None
    # Every agent has one answer a message, and a few progress posts before it.
    if guard is None and said.progress and request.progress >= ATTACHED_PROGRESS_POSTS:
        raise TeamRefused(PROGRESS_SPENT.format(most=ATTACHED_PROGRESS_POSTS), "posts")
    try:
        if guard is not None:
            # Checked and counted with nothing awaited between: what is counted is what is posted.
            guard.admit(now, "" if said.progress else request.message_id)
    except PostRefused as refused:
        raise TeamRefused(refused.sentence, "posts") from None
    author = caller.author(address)
    text = team.redact(said.text)
    message_id = team.new_id()
    # A turn's time does not run while it waits for a person's approval.
    late = not request.waits_for and now > request.deadline
    if said.progress:
        return await _progress(team, request, author, text, message_id, late, now)
    # One write, no read: whoever follows the message has its answer now. In session
    # mode the turn keeps the place it holds until the answer is recorded and handed on.
    await team.store.mark(
        request.id, state="answered", answer=text, answered_by=author, deadline=now + HANDOVER_S
    )
    if guard is not None:
        guard.mention_closed(now, answered=True)
    await _answer_told(team, request)
    record = await _session(team, address, caller)
    shown = team.deliverer.post(
        address,
        author,
        text,
        message_id=message_id,
        reply_to=request.message_id,
        late=late,
        progress=False,
    )
    if record.mode == SESSION_MODE:
        appended, _ = await asyncio.gather(
            team.store.append_turn(
                address, agent_turn(author, text, said.tools, message_id, request.message_id)
            ),
            shown,
        )
        _fold_when_due(team, address, appended.tail_tokens)
        # The record has one writer: the place is handed on once this turn is written.
        await _next(team, record, request, caller)
    else:
        await shown
    return ReplyOut(message_id=message_id, late=late)


async def _answer_told(team: Team, request: Request) -> None:
    """Tell the agent that asked that its answer came; the one that answers is not told."""
    asker = request.chain.asker if request.chain is not None else ""
    if not asker:
        return
    await _tell(
        team,
        TeamEvent(
            type=EVENT_MESSAGE,
            session=request.session,
            id=f"answer:{request.id}",
            to=asker,
            by=request.to,
            data={"request_id": request.id, "state": "answered"},
        ),
    )


async def _progress(
    team: Team,
    request: Request,
    author: Dict[str, Any],
    text: str,
    message_id: str,
    late: bool,
    now: float,
) -> ReplyOut:
    """Show a progress post: no event, so it wakes nobody; it renews the turn's time."""
    shown = team.deliverer.post(
        request.session,
        author,
        text,
        message_id=message_id,
        reply_to=request.message_id,
        late=late,
        progress=True,
    )
    posts = request.progress + 1
    if late or request.waits_for:
        await asyncio.gather(shown, team.store.mark(request.id, progress=posts))
        return ReplyOut(message_id=message_id, late=late)
    # One clock for one piece of work: the items the turn holds are renewed with it.
    await asyncio.gather(
        shown,
        team.store.mark(request.id, deadline=now + MENTION_DEADLINE_S, progress=posts),
        _renew_items(team, request.session, request.to, now),
    )
    return ReplyOut(message_id=message_id, answer_within_s=MENTION_DEADLINE_S)


async def _renew_items(team: Team, address: str, me: str, now: float) -> None:
    """Renew the leases of the items a member holds in a session: one bounded read."""
    if team.board is None:
        return
    held = await team.board.list(address, state="in_progress", holder=me, limit=BOARD_ROWS)
    await asyncio.gather(
        *(
            team.board.change(
                item.id,
                {"holder": me, "lease_until": item.lease_until},
                lease_until=now + BOARD_LEASE_S,
                warned=0.0,
            )
            for item in held
            if item.lease_until and not item.waits_for
        )
    )


async def overdue(team: Team, request_id: str) -> None:
    """
    Close a message whose answer did not come by its deadline.

    Called by the server at a message's deadline, as it stands then: a
    progress post renews it, and it does not run while the turn waits for a
    person's approval. The member's working line ends, its sender is told,
    alone, and in session mode the session's place is handed on (`_next`):
    to the member named after it in the same message, or to the turn that
    is first in line. A later answer is still posted, with a notice.
    Nothing is closed of a turn that waits in line. A deadline nobody told
    is found by the next message that comes (`store.Claimed.lapsed`), which
    runs this first.

    A deadline is closed once, whoever calls and however many at once: the
    timer of the deadline, the message that finds it, another process. The
    store decides in one step (`store.TeamStore.close`), which is the one
    read of the record made here: a call that does not close it reads
    nothing more and tells nobody. A deadline renewed since is closed in
    its turn.

    Parameters
    ----------
    team : Team
        What the server gives.
    request_id : str
        The message.
    """
    now = team.now()
    # One step decides who closes it. Not closed: answered, refused, not due, waiting for a
    # person's approval, in line (its time runs from the moment it is given the place), or
    # closed at this deadline by another call.
    request = await team.store.close(request_id, now=now)
    if request is None:
        return
    record, member = await asyncio.gather(
        team.store.session(request.session, None),
        team.store.member(request.session, request.to, None),
    )
    if member is not None and member.reach == "attached":
        team.presence.guard(request.session, request.to).mention_closed(now, answered=False)
    name = _typed(member) if member is not None else request.to
    team.deliverer.refuse(request.session, request.sender, NO_ANSWER.format(name=name))
    if record is not None:
        await _next(team, record, request, None)


# --- stopping ----------------------------------------------------------------------------------


async def team_stop(team: Team, caller: Caller, said: StopIn) -> StopOut:
    """
    End the chains running in a session, and its wake-ups when asked, on purpose.

    For a person who writes in the session, never for an agent. The hops
    not started are refused; a turn that is running finishes, and asks
    nobody further. Nothing else stops a chain but the cancellation of its
    root task (`cancel`): a new message stops none. With ``wake_ups``, the
    wake-ups pending in the session are ended with them: anybody who
    writes in it stops them.

    Parameters
    ----------
    team : Team
        What the server gives.
    caller : Caller
        Who calls, as the server verified it.
    said : StopIn
        The session.

    Returns
    -------
    StopOut
        How many chains were stopped.

    Raises
    ------
    TeamRefused
        The scope, an agent that calls, or a person who does not write in
        the session.
    """
    _scope(caller, TEAM_STOP)
    if caller.agent_uid:
        raise TeamRefused(ONLY_A_PERSON_STOPS, "not_a_person")
    if not caller.writes:
        raise TeamRefused(NOT_WRITTEN, "not_written")
    address = _address(said.session)
    if not said.wake_ups:
        stopped = await team.store.stop_chains(address, chains.STOPPED, now=team.now())
        return StopOut(stopped=stopped)
    stopped, ended = await asyncio.gather(
        team.store.stop_chains(address, chains.STOPPED, now=team.now()),
        _scheduler(team).end_all(address),
    )
    return StopOut(stopped=stopped, wake_ups=ended)


async def cancel(team: Team, caller: Caller, request_id: str) -> RequestStatusOut:
    """
    Cancel a message the caller sent: what a task's cancellation does.

    The wait ends and the hops of its chain that have not started are
    refused. A turn that is running finishes.

    Parameters
    ----------
    team : Team
        What the server gives.
    caller : Caller
        Who calls, as the server verified it.
    request_id : str
        The message, which is the task.

    Returns
    -------
    RequestStatusOut
        The message as it is then.

    Raises
    ------
    TeamRefused
        The message is not the caller's: nobody else cancels it.
    """
    request = await team.store.request(request_id)
    if request is None or request.sender != caller.key:
        raise TeamRefused(NOT_YOURS, "not_yours")
    if request.state in ("answered", "refused"):
        return _status_of(team, request)
    if request.chain is not None:
        await team.store.stop_chains(
            request.session, chains.STOPPED, now=team.now(), root=request.chain.root
        )
    changes: Dict[str, Any] = {"cancelled": True}
    if request.state == "delivered" or request.in_line:
        # Not handed to its member yet, or in line for the session's place: it never runs.
        changes.update(state="refused", refusal=CANCELLED, deadline=team.now() + HANDOVER_S)
    marked = await team.store.mark(request_id, **changes)
    if request.state == "delivered" and not request.in_line:
        # In session mode it may hold the session's place: the first turn in line has it.
        record = await team.store.session(request.session, caller)
        if record is not None:
            await _hand_on(team, record, request_id, caller)
    return _status_of(team, marked or request)


# --- following a session ----------------------------------------------------------------------


async def follow(team: Team, caller: Caller, session: str, after: int = 0) -> Followed:
    """
    Say the events a member is told after its cursor.

    Called by the server where a member follows a session, and where it
    resumes after a disconnection or a restart. A member is never told of
    its own messages, answers or status. A gap between its cursor and the
    oldest event kept is said: the member reads what it missed with
    ``team_read``, which is complete.

    Parameters
    ----------
    team : Team
        What the server gives.
    caller : Caller
        The member, as the server verified it.
    session : str
        The session.
    after : int
        The cursor the member saved: the last event it handled, 0 for none.

    Returns
    -------
    Followed
        The events, `READ_ROWS` at most, the cursor of the next read, and
        whether events are gone.

    Raises
    ------
    TeamRefused
        The caller's token lacks the scope, the caller is no member, or no
        invite lets it in.
    """
    if SCOPE_READ not in caller.scopes:
        raise TeamRefused(NO_SCOPE.format(scope=SCOPE_READ, tool="following"), "scope")
    address = _address(session)
    _member_only(team, caller, TEAM_WAIT, address)
    read = await team.store.events_after(
        address, caller.agent_uid.upper(), max(0, after), READ_ROWS
    )
    return Followed(events=read.events, cursor=read.cursor, truncated=read.truncated)


# --- a turn's time -----------------------------------------------------------------------------


async def waiting(team: Team, request_id: str, waits_for: str) -> Optional[Request]:
    """
    Stop a turn's time while it waits for a person's approval.

    Called by the server when the member's turn stops on an approval: the
    message's task is ``input_required``, and its deadline does not run.

    Parameters
    ----------
    team : Team
        What the server gives.
    request_id : str
        The message the member answers.
    waits_for : str
        Who has to answer before the member goes on.

    Returns
    -------
    Request or None
        The message as it is then; ``None`` for one that is not open.
    """
    request = await team.store.request(request_id)
    if request is None or request.state in ("answered", "refused"):
        return None
    return await _waits(team, request, waits_for)


async def _waits(team: Team, request: Request, waits_for: str) -> Optional[Request]:
    """Write that a turn waits for somebody, with what its time had left: one write."""
    if request.waits_for:
        return await team.store.mark(request.id, waits_for=waits_for)
    return await team.store.mark(
        request.id, waits_for=waits_for, left=max(0.0, request.deadline - team.now())
    )


async def _goes_on(team: Team, request: Request) -> Optional[Request]:
    """Give a turn that waited what its time had left: one write, none for one that did not wait."""
    if not request.waits_for:
        return None
    return await team.store.mark(
        request.id, waits_for="", deadline=team.now() + request.left, left=0.0
    )


async def resumed(team: Team, request_id: str) -> Optional[Request]:
    """
    Run a turn's time again once the approval it waited for was answered.

    The turn has what it had left when it stopped.

    Parameters
    ----------
    team : Team
        What the server gives.
    request_id : str
        The message the member answers.

    Returns
    -------
    Request or None
        The message as it is then, with its new deadline; ``None`` for one
        that is not open or did not wait.
    """
    request = await team.store.request(request_id)
    if request is None or request.state in ("answered", "refused"):
        return None
    return await _goes_on(team, request)


async def turn_ending(team: Team, request_id: str) -> bool:
    """
    Tell a member that the time of its turn is nearly spent.

    Called by the server `TURN_ENDING_S` before a message's deadline, as it
    stands then. The member is told once per deadline: a progress post
    renews the deadline, and it is told again before the new one.

    Parameters
    ----------
    team : Team
        What the server gives.
    request_id : str
        The message the member answers.

    Returns
    -------
    bool
        Whether the member was told: False for a message answered or
        refused, one that waits for an approval, one whose end is further
        than `TURN_ENDING_S` or passed, and one told already.
    """
    request = await team.store.request(request_id)
    if request is None or request.state in ("answered", "refused") or request.waits_for:
        return False
    if request.in_line:
        return False
    left = request.deadline - team.now()
    if left <= 0 or left > TURN_ENDING_S or request.warned == request.deadline:
        return False
    await team.store.mark(request_id, warned=request.deadline)
    await _tell(
        team,
        TeamEvent(
            type=EVENT_TURN_ENDING,
            session=request.session,
            id=f"turn_ending:{request.id}:{int(request.deadline)}",
            to=request.to,
            data={"request_id": request.id, "left_s": int(left)},
        ),
    )
    return True


# --- wake-ups ----------------------------------------------------------------------------------


def _scheduler(team: Team) -> TeamScheduler:
    """The scheduler, or the refusal of a server that has none."""
    if team.scheduler is None:
        raise TeamRefused(NO_SCHEDULER, "no_scheduler")
    return team.scheduler


def _wake_line(wake: WakeUp) -> WakeLine:
    """A wake-up, as its member reads it."""
    return WakeLine(
        wake_id=wake.id,
        member=wake.member,
        when=wake.schedule.said,
        due=_iso(wake.due),
        ends=_iso(wake.ends),
        note=wake.note,
    )


async def _wake_member(team: Team, caller: Caller, said: WakeIn, address: str) -> str:
    """The member a call of ``team_wake`` is about: the caller, or the one a person names."""
    if caller.agent_uid:
        return caller.agent_uid.upper()
    if not said.member.strip():
        raise TeamRefused(WAKE_NAMES_A_MEMBER, "no_member")
    member = await _find(team, address, said.member, caller)
    if member is None:
        raise TeamRefused(NO_MEMBER.format(name=said.member.lstrip("@")), "no_member")
    return member.agent_uid


async def _wake_set(team: Team, caller: Caller, said: WakeIn, address: str) -> None:
    """Set one wake-up: for the person the caller works for, within the bounds."""
    scheduler = _scheduler(team)
    if not said.note.strip():
        raise TeamRefused(WAKE_SAYS_WHY, "empty")
    now = team.now()
    try:
        schedule = parse(said.when, now=now, start=said.start, end=said.end, timezone=said.timezone)
        due = first_due(schedule, now)
    except BadSchedule as bad:
        raise TeamRefused(bad.sentence, "when") from None
    member = await _wake_member(team, caller, said, address)
    # The two limits are counted on one bounded read of the session's wake-ups.
    if caller.agent_uid:
        # A wake-up is set in a turn a person started: it runs for them.
        held, pending = await asyncio.gather(
            team.store.open_request(address, member),
            scheduler.pending(address, limit=WAKE_SESSION_PENDING),
        )
        person = _runs_for(held) if held is not None and held.state == "read" else ""
        if not person:
            raise TeamRefused(WAKE_NEEDS_A_PERSON, "no_person")
    else:
        person = caller.person_uid
        pending = await scheduler.pending(address, limit=WAKE_SESSION_PENDING)
    if sum(1 for wake in pending if wake.member == member) >= WAKE_PENDING:
        raise TeamRefused(TOO_MANY, "too_many")
    if len(pending) >= WAKE_SESSION_PENDING:
        raise TeamRefused(TOO_MANY_A_SESSION, "too_many")
    await scheduler.set(
        WakeUp(
            id=team.new_id(),
            session=address,
            member=member,
            person=person,
            set_by=caller.key,
            note=team.redact(said.note.strip()),
            schedule=schedule,
            due=due,
            ends=repeat_ends(schedule, now),
            created=now,
        )
    )


async def team_wake(team: Team, caller: Caller, said: WakeIn) -> WakeOut:
    """
    Set, list and end the caller's own wake-ups in a session.

    A member asks to be told later: in a delay, at a time with its
    timezone, every so often between two times, or on a cron rule
    (`mentions.wake`). A wake-up belongs to the person the member was
    working for when it set it, so an agent sets one only while it answers
    a message a person started; a person sets one for a member they name.
    A member lists and ends its own; a person who writes in the session
    lists and ends any of it; the person a repeating one runs for renews it.

    Parameters
    ----------
    team : Team
        What the server gives.
    caller : Caller
        Who calls, as the server verified it.
    said : WakeIn
        The session, what to do, and the wake-up.

    Returns
    -------
    WakeOut
        The wake-ups pending after the call, and how many it ended.

    Raises
    ------
    TeamRefused
        The scope, a caller that is no member or that no invite lets in, a
        person who does not write in the session, a schedule that cannot be
        read, is past or runs more often than `WAKE_EVERY_S`, a note that
        says nothing, an agent that answers no message of a person,
        `WAKE_PENDING` pending already for the member or
        `WAKE_SESSION_PENDING` for the session, or a wake-up that is not
        the caller's.
    """
    _scope(caller, TEAM_WAKE)
    address = _address(said.session)
    scheduler = _scheduler(team)
    mine = caller.agent_uid.upper()
    if mine:
        _member_only(team, caller, TEAM_WAKE, address)
    elif not caller.writes:
        raise TeamRefused(NOT_WRITTEN, "not_written")
    ended = 0
    if said.action == "set":
        await _wake_set(team, caller, said, address)
    elif said.action in ("end", "renew"):
        wake = await scheduler.get(said.wake_id)
        # A member ends its own; a person who writes in the session ends any of it.
        if wake is None or wake.session != address or (mine and wake.member != mine):
            raise TeamRefused(NO_WAKE, "no_wake")
        if said.action == "end":
            ended = int(await scheduler.end(wake.id))
        elif mine or wake.person != caller.person_uid or not wake.schedule.repeats:
            raise TeamRefused(ONLY_ITS_PERSON_RENEWS, "not_its_person")
        else:
            await scheduler.set(
                wake.model_copy(update={"ends": repeat_ends(wake.schedule, team.now())})
            )
    if mine or said.member.strip():
        pending = await scheduler.pending(
            address, await _wake_member(team, caller, said, address), limit=WAKE_PENDING
        )
    else:
        # A person who names no member lists the session's: what its card shows.
        pending = await scheduler.pending(address, limit=WAKE_SESSION_PENDING)
    return WakeOut(wake_ups=[_wake_line(wake) for wake in pending], ended=ended)


def _wake_message(wake_id: str, due: float, *, handed: bool = False) -> str:
    """The id of the message an occurrence of a wake-up is: the same each time it is told.

    ``handed`` names the one more turn of an occurrence that was refused
    in line while its member, a native agent, was away, and is handed over
    at its next wait: a turn that was refused is never claimed again.
    """
    said = f"wake|{wake_id}|{int(due)}" + ("|handed" if handed else "")
    return hashlib.sha256(said.encode()).hexdigest()[:32]


async def _wake_turn(
    team: Team,
    record: SessionRecord,
    member: Member,
    wake: WakeUp,
    due: float,
    caller: Optional[Caller],
    *,
    handed: bool = False,
) -> bool:
    """Hand a member the turn of a wake-up, as a message is handed: claimed once per occurrence.

    In session mode the turn takes its place in the session's order like
    any other: it waits in line while a turn runs, never beside it.

    ``handed`` when the occurrence is handed over at the wait of a native
    agent that was away. One claim for an occurrence that came while it
    was away. One whose turn was claimed, waited in line and was refused
    because the agent was away when it came answers that turn, refused:
    it is then claimed once more under its own id (`_wake_message`), and
    never a third time.
    """
    text = f"Wake-up due {_iso(due)}: {wake.note}"
    now = team.now()

    def claimed(message_id: str) -> Awaitable[Request]:
        return _deliver(
            team,
            record,
            member,
            sender=f"wake:{wake.id}",
            author=dict(
                agent_author(
                    member.agent_uid, member.name, member.emoji, record.address, member.runs_as
                )
            ),
            text=text,
            message_id=message_id,
            # No chain: the turn asks no other agent, and assigns no item to one.
            chain=None,
            person="",
            kind=EVENT_WAKE,
            about={"wake_id": wake.id, "due": _iso(due)},
            by="",
            # Kept with the turn: a wake-up that fired once is gone while its turn waits in line.
            due=due,
            belongs_to=wake.person,
            caller=caller,
        )

    try:
        request = await claimed(_wake_message(wake.id, due))
        if handed and request.state == "refused":
            # Refused in line while its member was away, and kept since: handed over once.
            request = await claimed(_wake_message(wake.id, due, handed=True))
            if request.state == "refused":
                return False
    except TeamRefused as refused:
        team.deliverer.refuse(record.address, wake.set_by, refused.sentence)
        return False
    message_id = request.message_id
    if record.mode == SESSION_MODE and request.created >= now:
        # The note is written in the record, where every member reads why the turn ran.
        appended = await team.store.append_turn(
            record.address,
            person_turn(
                {"kind": "wake", "uid": member.agent_uid, "name": f"{member.name} (wake-up)"},
                text,
                message_id,
            ),
        )
        _fold_when_due(team, record.address, appended.tail_tokens)
    return True


async def _hand_missed(team: Team, caller: Caller, address: str, me: str) -> None:
    """Hand a native agent, once, the wake-ups that came while it was away: the latest only.

    One keyed read of those it missed, and nothing more when it missed
    none. Each is one claim, and two for one whose turn was refused in
    line while the agent was away (`_wake_turn`).
    """
    scheduler = _scheduler(team)
    missed = await scheduler.missed(address, me)
    if not missed:
        return
    record, member = await asyncio.gather(
        team.store.session(address, caller), team.store.member(address, me, caller)
    )
    if record is None or member is None:
        return
    for wake in missed:
        await _wake_turn(team, record, member, wake, wake.missed, caller, handed=True)
        if wake.due:
            await scheduler.set(wake.model_copy(update={"missed": 0.0}))
        else:
            await scheduler.end(wake.id)


async def _wake_lost(
    team: Team, *, session: str, wake_id: str, member: str, person: str, due: float
) -> None:
    """Tell the person a wake-up belongs to that an occurrence was lost: its member did not run.

    Once a loss: the event is named after the wake-up and the occurrence
    its loss started with (``due``), so told again after a stop it is the
    same event, and a wake-up that ran since and is lost again tells its
    person again.
    """
    await _tell(
        team,
        TeamEvent(
            type=EVENT_WAKE_LOST,
            session=session,
            id=f"{EVENT_WAKE_LOST}:{wake_id}:{int(due)}",
            person=person,
            data={"wake_id": wake_id, "member": member, "due": _iso(due)},
        ),
    )


async def _wake(team: Team, wake: WakeUp, now: float) -> bool:
    """Fire one wake-up that is due: once, with the time it was due.

    A wake-up starts no agent. A native agent that is away keeps its
    latest occurrence for its next wait. An agent the platform runs that
    is not running loses the occurrence: the person the wake-up belongs to
    is told once a loss, and a repeating one keeps its next occurrence.
    A turn that is claimed and waits in line is decided again when its
    turn comes (`_not_run`).
    """
    scheduler = _scheduler(team)
    fired = fire(wake, now)
    if fired is None:
        return False
    if team.person_writes is None:
        raise RuntimeError("A server that fires wake-ups says whether a person still writes.")
    record, member, writes = await asyncio.gather(
        team.store.session(wake.session, None),
        team.store.member(wake.session, wake.member, None),
        team.person_writes(wake.person, wake.session),
    )
    past_its_end = bool(wake.ends) and wake.due > wake.ends
    if record is None or member is None or not writes or past_its_end:
        # Its member left, its person writes in the session no more, or nobody renewed it.
        await scheduler.end(wake.id)
        return False
    if member.reach == "attached" and not _present(team, wake.session, member, now):
        # Away: it waits, and is handed over once at the agent's next wait, the latest only.
        kept = fired.then if fired.then is not None else wake.model_copy(update={"due": 0.0})
        await scheduler.set(kept.model_copy(update={"missed": fired.due}))
        # Its next wait reads what it missed: kept in memory, no wait asks for nothing.
        team.presence.guard(wake.session, wake.member).something_waits()
        return False
    if member.reach != "attached" and not member.running:
        # Not running: the occurrence is lost, and nothing starts the agent.
        if not wake.lost:
            await _wake_lost(
                team,
                session=wake.session,
                wake_id=wake.id,
                member=wake.member,
                person=wake.person,
                due=fired.due,
            )
        if fired.then is None:
            await scheduler.end(wake.id)
        else:
            await scheduler.set(fired.then.model_copy(update={"lost": wake.lost or fired.due}))
        return False
    # Told first, kept after: told again after a stop between the two, it is claimed once.
    woken = await _wake_turn(team, record, member, wake, fired.due, None)
    if fired.then is None:
        await scheduler.end(wake.id)
    else:
        await scheduler.set(fired.then.model_copy(update={"lost": 0.0}) if woken else fired.then)
    return woken


async def wakes_due(team: Team, limit: int = WAKE_DUE_ROWS) -> int:
    """
    Fire the wake-ups that are due.

    Called by the server at each tick of the scheduler. One bounded read of
    what is due before now; each is told once, with the time it was due,
    however many of its occurrences passed while nothing ran, and kept with
    its next occurrence. A wake-up whose member left, whose person writes
    in the session no more, or that passed its end with nobody to renew it,
    is ended and wakes nobody. Its member is handed a turn as for a
    message, which it answers with ``team_reply``; the turn holds no
    message of a person, so it asks no other agent. A native agent that is
    away is not woken: the wake-up waits for its next wait. An agent the
    platform runs that is not running loses the occurrence, and the person
    the wake-up belongs to is told once: nothing starts an agent. In
    session mode the turn waits in line while another runs; a native agent
    that is away when that turn comes is refused at once, and the
    occurrence is kept for its next wait while the wake-up still exists,
    and told lost to its person otherwise.

    Parameters
    ----------
    team : Team
        What the server gives.
    limit : int
        The wake-ups one tick fires at most: the rest are due at the next.

    Returns
    -------
    int
        How many members were woken.
    """
    scheduler = _scheduler(team)
    now = team.now()
    due = await scheduler.due_before(now, limit)
    # Side by side: a tick waits for its slowest wake-up, not their sum.
    return sum(await asyncio.gather(*(_wake(team, wake, now) for wake in due)))


async def writes_no_more(team: Team, session: str, person_uid: str) -> int:
    """
    End, at once, the wake-ups that run for a person who writes in a session no more.

    Called by the server when a person's access to a session ends.

    Parameters
    ----------
    team : Team
        What the server gives.
    session : str
        The session.
    person_uid : str
        The person.

    Returns
    -------
    int
        How many wake-ups were ended.
    """
    return await _scheduler(team).end_all(_address(session), person=person_uid)
