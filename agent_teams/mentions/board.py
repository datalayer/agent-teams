# Copyright (c) 2025-2026 Datalayer, Inc.
#
# BSD 3-Clause License

"""The board: the work items of a session, and the same bounds as its messages.

Messages ask and answer. Work that is split, handed over and waited for
needs a place of its own: each session has one board of work items
(`Item`), in both modes. An item has a title and a text, a state
(``blocked``, ``ready``, ``in_progress``, ``done``), an assignee (the
member it is meant for; none: any member takes it), a holder (the member
that took it, under a lease), the items it waits for (``blocked_by``),
labels, the message it came from and, once it ended, an outcome.

| Tool | Function | Scope |
| --- | --- | --- |
| ``team_board_list`` | `team_board_list` | ``teams:read`` |
| ``team_board_add`` | `team_board_add` | ``teams:message`` |
| ``team_board_take`` | `team_board_take` | ``teams:message`` |
| ``team_board_update`` | `team_board_update` | ``teams:message`` |
| ``team_board_finish`` | `team_board_finish` | ``teams:message`` |

Like the team tools (`mentions.tools`), each is a function given a `Team`
(with its ``board``, a `BoardStore`), the `Caller` the server verified and
the tool's input. Beside them, what a server calls itself: `lease_ending`
and `lease_lapsed` at the two times of a lease, `not_taken` at the time an
item told to its assignee was to be taken by, `item_waiting` and
`item_resumed` around a person's approval, and `expire_done`.

**Holding is a lease.** A holder has an item `BOARD_LEASE_S` seconds,
renewed by each ``team_board_update`` and by each progress post of the turn
that works on it (`tools.team_reply`): one clock for one piece of work. A
``team_board_update`` is not a post. The holder is told when
`BOARD_LEASE_ENDING_S` are left. A lease that ends gives the item back,
``ready``, with a note of who held it. It does not run while the item
waits for a person's approval. The platform cannot stop an agent that
lost its lease: its late ``team_board_finish`` is refused in a sentence.

**An item told and not taken is released.** An assignee that was told of
a ready item has `BOARD_LEASE_S` seconds to take it (`Item.take_by`). Past
that the item is released (`not_taken`): it has no assignee, so it is
ready for any member, and the member (or the person) that added it is told
once (`contract.EVENT_ITEM_RELEASED`). An item that waits to be handed to
a native agent that is away was told to nobody: its time has not started.
Assigning an item to the member it is assigned to changes nothing of what
that member was told, nor of its time to take it.

**A turn that has not started does not outlive what it was for.** When an
item its assignee was told of and did not take is released, assigned to
another, unassigned, released or cancelled by a person, the turn that told
that assignee is refused if it has not started (it waits in line for a
shared session's place, or for the wait of a native agent): it never
starts a member for an item that is no longer its own (`_untold`). One
keyed read of that turn, where an item was told and not taken; a turn that
started finishes.

**Only who has to act is told.** `contract.EVENT_ITEM_READY` to the
assignee alone, and to nobody for an item with none: a member finds it
when it reads the board. `contract.EVENT_LEASE_ENDING` to the holder.
`contract.EVENT_ITEM_FINISHED` to the item's creator; an item that waited
for it and waits for nothing else becomes ``ready``, and its assignee is
told that. `contract.EVENT_ITEM_BLOCKED` to the creator of an item whose
wait was cancelled, and `contract.EVENT_ITEM_RELEASED` to the creator of
one its assignee did not take in time. Never to the member whose act it is.

**A ready item starts a turn of its assignee as a message does**
(`tools._deliver`): claimed once, with a turn's time, in the chain the
item was made in. For a native agent that is away the item waits, and is
handed over at its next wait (`hand_ready`): nobody waits for an answer,
so nothing is refused.

**A board is not a way around the bounds of messages.** A person adds and
assigns items under their limit per minute. An agent adds an item only in
a turn a person started: while it answers a message, or holds an item. An
item an agent assigns to another agent is a hop of that person's chain
(`mentions.chain`): the hops, the turns and the same-account rule apply,
and session mode has none. A wake-up's turn holds no message of a person:
it takes, updates and finishes its member's own items, and adds none. In
session mode the assignees of items that become ready together run one
after the other. A board holds `BOARD_OPEN_ITEMS` items not done. A
native agent acts under its invite, asked at each call. A member of
another account than the session's sees the items assigned to it and no
other: not their titles, their labels or that they exist.

**Speed.** A wait reads the board only for a native agent that was away:
one bounded read of the ready items assigned to it (`hand_ready`), and
none for a member that was present all along. ``team_board_list`` is one
bounded query after a cursor. A take and
an end are one write that holds only when the item is still as it was
read. An end reads only the items that list the ended one
(`BoardStore.waiting_on`), and what those still wait for in one keyed
read: the board is never scanned. A cycle is looked for by a walk that
reads a level at a time and stops at `BOARD_OPEN_ITEMS` items.
"""

from __future__ import annotations

import asyncio
import bisect
import hashlib
from typing import (
    Any,
    Awaitable,
    Dict,
    List,
    Literal,
    Mapping,
    Optional,
    Protocol,
    Sequence,
    Tuple,
)

from pydantic import BaseModel, ConfigDict, Field

from . import chain as chains
from .contract import (
    BOARD_ADD,
    BOARD_BLOCKED_BY,
    BOARD_DONE_DAYS,
    BOARD_FINISH,
    BOARD_LABELS,
    BOARD_LEASE_ENDING_S,
    BOARD_LEASE_S,
    BOARD_LIST,
    BOARD_OPEN_ITEMS,
    BOARD_ROWS,
    BOARD_TAKE,
    BOARD_TITLE_CHARS,
    BOARD_UPDATE,
    EVENT_ITEM_BLOCKED,
    EVENT_ITEM_FINISHED,
    EVENT_ITEM_READY,
    EVENT_ITEM_RELEASED,
    EVENT_LEASE_ENDING,
    MAX_POST_CHARS,
    QUEUED_MENTIONS,
    SESSION_MODE,
    TEAM_MODE,
    Chain,
    ItemState,
    Outcome,
    same_account,
)
from .envelope import quoted_turn
from .shared import agent_turn, may_join
from .store import Caller, Member, SessionRecord, TeamEvent
from .tools import (
    HANDOVER_S,
    NO_MEMBER,
    NO_SESSION,
    NOT_READ,
    NOT_WRITTEN,
    TOO_LONG,
    Team,
    TeamRefused,
    _address,
    _by,
    _deliver,
    _find,
    _fold_when_due,
    _In,
    _member_only,
    _next,
    _Out,
    _present,
    _rate,
    _runs_for,
    _scope,
    _tell,
    _typed,
)

__all__ = [
    "BoardAddIn",
    "BoardFinishIn",
    "BoardListIn",
    "BoardListOut",
    "BoardStore",
    "BoardTakeIn",
    "BoardUpdateIn",
    "Item",
    "ItemOut",
    "MemoryBoard",
    "expire_done",
    "hand_ready",
    "item_resumed",
    "item_waiting",
    "lease_ending",
    "lease_lapsed",
    "not_taken",
    "team_board_add",
    "team_board_finish",
    "team_board_list",
    "team_board_take",
    "team_board_update",
]

#: Said to a server that serves no board.
NO_BOARD = "The board is not served here."
#: Said of an item the session's board does not hold, or that the caller does not see.
NO_ITEM = "No such item on this session's board."
#: Said of a board that holds `BOARD_OPEN_ITEMS` items not done.
BOARD_FULL = (
    f"The board holds {BOARD_OPEN_ITEMS} items that are not done, the most: finish or "
    f"cancel one first."
)
#: Said of an item with too many labels, or that waits for too many items.
TOO_MANY_LABELS = f"An item has {BOARD_LABELS} labels at most."
TOO_MANY_BLOCKERS = f"An item waits for {BOARD_BLOCKED_BY} items at most."
#: Said of an item that would wait for itself, through the items it names.
CYCLE = "That would make the item wait for itself: an item never waits in a circle."
#: Said of an item whose wait goes through too many items to be checked.
TOO_DEEP = "What that item would wait for goes through too many items to be checked."
#: Said of an item that would wait for a cancelled one.
BLOCKER_CANCELLED = "An item never waits for a cancelled one: it would wait for ever."
#: Said to an agent that adds an item outside a turn a person started.
ADD_NEEDS_A_PERSON = (
    "An agent adds an item only in a turn a person started: while you answer a "
    "message, or for an item you hold (for_item). You are in neither."
)
#: Said of an item that is not ``ready``.
NOT_READY = "That item is {state}: only a ready item is taken."
#: Said of an item meant for another member.
ASSIGNED_TO_ANOTHER = "That item is assigned to another member."
#: Said to a caller that changes or ends an item it does not hold.
NOT_HOLDER = "You do not hold that item: take it first (team_board_take)."
#: Said to an agent whose lease ended before it renewed or ended its item.
LEASE_ENDED = (
    "Your lease on that item ended: it was given back, ready, for whoever takes it. "
    "What you did since is not its result."
)
#: Said of an item that is done.
ALREADY_DONE = "That item is done."
#: Said to a person who ends an item as done.
PERSON_RELEASES_OR_CANCELS = (
    "A person releases or cancels an item: only the member that holds it ends it as done."
)
#: Said to an agent that changes an assignee and did not make the item.
NOT_CREATOR = (
    "Only the item's creator, or a person who writes in the session, changes its assignee."
)
#: Said to a person who takes an item.
ONLY_A_MEMBER_TAKES = "Only an agent that is a member of the session takes an item."
#: The notes of an item given back.
LEASE_NOTE = "Its lease ended while {name} held it."
RELEASED_NOTE = "Released by {name}."
NOT_TAKEN_NOTE = "{name} was told of it and did not take it in time."
#: What the turn that told an assignee of an item is refused with, when it had
#: not started and the item is no longer that member's to take.
NO_LONGER_ASSIGNED = "The item that turn was for is no longer assigned to its member."
#: What a member is handed when an item is ready for it: never the item's text.
READY_TEXT = (
    "An item of the board is ready for you: {title} (item {item_id}). Read it with "
    "team_board_list, take it with team_board_take, and end it with team_board_finish."
)

_DONE_S = BOARD_DONE_DAYS * 86400


class Item(BaseModel):
    """
    One work item of a session's board.

    Attributes
    ----------
    id : str
        What names it.
    seq : int
        Its place on the board, given by the store: the cursor of a list.
    session : str
        The session whose board it is on.
    title : str
        What is to be done, in a line.
    text : str
        What is to be done, `contract.MAX_POST_CHARS` at most.
    state : ItemState
        ``blocked``, ``ready``, ``in_progress`` or ``done``.
    assignee : str
        The ULID of the member it is meant for; ``""``: any member takes it.
    holder : str
        The ULID of the member that took it, under a lease; ``""`` for none.
    blocked_by : tuple of str
        The ids of the items it waits for: it is ``blocked`` until they are done.
    labels : tuple of str
        Its labels, `contract.BOARD_LABELS` at most.
    message_id : str
        The message it came from: its result is posted as an answer to it.
    outcome : str
        How it ended: ``done`` or ``cancelled`` once ``done``; ``released``
        on an item given back, until it is taken again; ``""`` otherwise.
    result : str
        What its holder ended it with.
    chain : Chain or None
        In team mode, the chain of the turn it was made in, written by the
        server: every turn it starts runs for that chain's person.
    person : str
        The person it runs for.
    creator : str
        Who made it (`store.Caller.key`).
    creator_agent : str
        The ULID of the agent that made it, ``""`` for a person.
    creator_person : str
        The person who made it, ``""`` for an agent.
    author : dict
        Its creator, as the server stamped it.
    told : str
        The id of the turn its assignee was handed for it; ``""`` while it
        waits to be handed over.
    take_by : float
        When an item told to its assignee is released unless it was taken:
        `BOARD_LEASE_S` after it was told; 0 for one told to nobody, taken
        or done.
    lease_until : float
        When its holder's lease ends; 0 with no holder, and while it waits.
    lease_left : float
        While it waits for a person's approval, or for other items: the
        seconds its holder's lease had left.
    waits_for : str
        Who has to answer before its holder goes on; ``""`` otherwise.
    warned : float
        The lease's end its holder was told of, so it is told once per lease.
    held_before : str
        The ULID of the member whose lease on it ended last.
    note : str
        Who held it before it was given back.
    then : tuple of str
        In session mode, the items whose assignees run after this one ends.
    created : float
        When it was made.
    updated : float
        When it changed last.
    finished : float
        When it was done; 0 before.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    id: str
    seq: int = 0
    session: str
    title: str = Field(min_length=1, max_length=BOARD_TITLE_CHARS)
    text: str = Field(default="", max_length=MAX_POST_CHARS)
    state: ItemState = "ready"
    assignee: str = ""
    holder: str = ""
    blocked_by: Tuple[str, ...] = Field(default=(), max_length=BOARD_BLOCKED_BY)
    labels: Tuple[str, ...] = Field(default=(), max_length=BOARD_LABELS)
    message_id: str = ""
    outcome: Literal["", "done", "released", "cancelled"] = ""
    result: str = Field(default="", max_length=MAX_POST_CHARS)
    chain: Optional[Chain] = None
    person: str = ""
    creator: str
    creator_agent: str = ""
    creator_person: str = ""
    author: Dict[str, Any] = Field(default_factory=dict)
    told: str = ""
    take_by: float = 0.0
    lease_until: float = 0.0
    lease_left: float = 0.0
    waits_for: str = ""
    warned: float = 0.0
    held_before: str = ""
    note: str = ""
    then: Tuple[str, ...] = ()
    created: float = 0.0
    updated: float = 0.0
    finished: float = 0.0

    @property
    def open(self) -> bool:
        """
        Whether it counts among the items not done.

        Returns
        -------
        bool
            False once ``done``.
        """
        return self.state != "done"

    @property
    def ended_well(self) -> bool:
        """
        Whether the items that wait for it wait no more.

        Returns
        -------
        bool
            True for an item done with the outcome ``done``.
        """
        return self.state == "done" and self.outcome == "done"

    def hop_for(self, agent_uid: str) -> bool:
        """
        Whether a turn of a member on this item is a hop of its chain.

        Parameters
        ----------
        agent_uid : str
            The member that works on it.

        Returns
        -------
        bool
            True when an agent made the item for another agent.
        """
        return bool(self.creator_agent) and self.creator_agent != agent_uid

    def runs_in(self, agent_uid: str) -> Optional[Chain]:
        """
        Say the chain a turn of a member on this item is in.

        Parameters
        ----------
        agent_uid : str
            The member that works on it.

        Returns
        -------
        Chain or None
            The chain it was made in; one hop further when an agent made it
            for another agent; ``None`` in session mode.
        """
        if self.chain is None or not self.hop_for(agent_uid):
            return self.chain
        return self.chain.asked_by(self.creator_agent)


# --- the store ---------------------------------------------------------------------------------


class BoardStore(Protocol):
    """Where the boards are kept. Every read is keyed or bounded: a board is never scanned."""

    def add(self, item: Item, *, most_open: int) -> Awaitable[Optional[Item]]:
        """Write a new item and give it its place, in one step.

        ``None`` when its board holds ``most_open`` items not done already.
        """
        ...

    def item(self, item_id: str) -> Awaitable[Optional[Item]]:
        """Say an item, by its id."""
        ...

    def items(self, item_ids: Sequence[str]) -> Awaitable[List[Item]]:
        """Say the items of some ids, in one keyed read; an id not held is left out."""
        ...

    def change(
        self, item_id: str, when: Mapping[str, Any], **changes: Any
    ) -> Awaitable[Optional[Item]]:
        """Write what changed of an item when it is still as ``when`` says, in one step.

        ``None`` when a field of ``when`` changed meanwhile: nothing is written.
        """
        ...

    def list(
        self,
        address: str,
        *,
        state: str = "",
        assignee: str = "",
        holder: str = "",
        label: str = "",
        after: int = 0,
        limit: int,
    ) -> Awaitable[List[Item]]:
        """Say the items of a board after a place, oldest first, ``limit`` at most: one query."""
        ...

    def waiting_on(self, item_id: str, limit: int) -> Awaitable[List[Item]]:
        """Say the items that list an item in their ``blocked_by``, ``limit`` at most."""
        ...

    def expire(self, address: str, before: float) -> Awaitable[int]:
        """Drop the items of a board done before a time: how many."""
        ...


class MemoryBoard:
    """
    The boards, held in one process.

    An item is read by its id, a board's items by their place, and the
    items that wait for one from a table of their own.
    """

    def __init__(self) -> None:
        self._items: Dict[str, Item] = {}
        #: session -> (seq, id), oldest first.
        self._of: Dict[str, List[Tuple[int, str]]] = {}
        self._seq: Dict[str, int] = {}
        self._open: Dict[str, int] = {}
        #: the id of an item -> the ids of the items that wait for it.
        self._waiting: Dict[str, Dict[str, None]] = {}

    def _waits(self, item_id: str, was: Sequence[str], now: Sequence[str]) -> None:
        """Keep the table of who waits for whom in step with an item's ``blocked_by``."""
        for blocker in was:
            self._waiting.get(blocker, {}).pop(item_id, None)
        for blocker in now:
            self._waiting.setdefault(blocker, {})[item_id] = None

    async def add(self, item: Item, *, most_open: int) -> Optional[Item]:
        """
        Write a new item and give it its place.

        Parameters
        ----------
        item : Item
            The item.
        most_open : int
            The items not done a board holds at most.

        Returns
        -------
        Item or None
            The item with its place; ``None`` for a board that is full.
        """
        if self._open.get(item.session, 0) >= most_open:
            return None
        seq = self._seq[item.session] = self._seq.get(item.session, 0) + 1
        placed = item.model_copy(update={"seq": seq})
        self._items[placed.id] = placed
        self._of.setdefault(placed.session, []).append((seq, placed.id))
        if placed.open:
            self._open[placed.session] = self._open.get(placed.session, 0) + 1
        self._waits(placed.id, (), placed.blocked_by)
        return placed

    async def item(self, item_id: str) -> Optional[Item]:
        """
        Say an item.

        Parameters
        ----------
        item_id : str
            Its id.

        Returns
        -------
        Item or None
            ``None`` for one not held.
        """
        return self._items.get(item_id)

    async def items(self, item_ids: Sequence[str]) -> List[Item]:
        """
        Say the items of some ids.

        Parameters
        ----------
        item_ids : sequence of str
            The ids.

        Returns
        -------
        list of Item
            Those held, in the order asked.
        """
        return [self._items[item_id] for item_id in item_ids if item_id in self._items]

    async def change(self, item_id: str, when: Mapping[str, Any], **changes: Any) -> Optional[Item]:
        """
        Write what changed of an item when it is still as it was read.

        Parameters
        ----------
        item_id : str
            Its id.
        when : Mapping
            The fields it must still have.
        **changes : Any
            The fields that changed.

        Returns
        -------
        Item or None
            The item as it is now; ``None`` when it changed meanwhile.
        """
        held = self._items.get(item_id)
        if held is None or any(getattr(held, name) != value for name, value in when.items()):
            return None
        changed = held.model_copy(update=changes)
        self._items[item_id] = changed
        if held.open != changed.open:
            self._open[held.session] = self._open.get(held.session, 0) + (1 if changed.open else -1)
        if held.blocked_by != changed.blocked_by:
            self._waits(item_id, held.blocked_by, changed.blocked_by)
        return changed

    async def list(
        self,
        address: str,
        *,
        state: str = "",
        assignee: str = "",
        holder: str = "",
        label: str = "",
        after: int = 0,
        limit: int,
    ) -> List[Item]:
        """
        Say the items of a board after a place.

        Parameters
        ----------
        address : str
            The session.
        state : str
            Only the items in this state; any when ``""``.
        assignee : str
            Only the items assigned to this member; any when ``""``.
        holder : str
            Only the items this member holds; any when ``""``.
        label : str
            Only the items with this label; any when ``""``.
        after : int
            The place after which they are read.
        limit : int
            How many at most.

        Returns
        -------
        list of Item
            Oldest first.
        """
        placed = self._of.get(address, [])
        found: List[Item] = []
        # A place is found by bisection: the read starts after the cursor.
        for _, item_id in placed[bisect.bisect_right(placed, (after, "\uffff")) :]:
            held = self._items[item_id]
            if (
                (state and held.state != state)
                or (assignee and held.assignee != assignee)
                or (holder and held.holder != holder)
                or (label and label not in held.labels)
            ):
                continue
            found.append(held)
            if len(found) == limit:
                break
        return found

    async def waiting_on(self, item_id: str, limit: int) -> List[Item]:
        """
        Say the items that wait for an item.

        Parameters
        ----------
        item_id : str
            The item waited for.
        limit : int
            How many at most.

        Returns
        -------
        list of Item
            The items that list it in their ``blocked_by``.
        """
        return [self._items[waiting] for waiting in list(self._waiting.get(item_id, {}))[:limit]]

    async def expire(self, address: str, before: float) -> int:
        """
        Drop the items of a board done before a time.

        Parameters
        ----------
        address : str
            The session.
        before : float
            The time, in seconds.

        Returns
        -------
        int
            How many were dropped.
        """
        placed = self._of.get(address, [])
        kept = []
        for entry in placed:
            held = self._items[entry[1]]
            if held.state == "done" and held.finished < before:
                del self._items[held.id]
                self._waits(held.id, held.blocked_by, ())
                self._waiting.pop(held.id, None)
            else:
                kept.append(entry)
        self._of[address] = kept
        return len(placed) - len(kept)


# --- the inputs and the outputs ----------------------------------------------------------------


class BoardListIn(_In):
    """
    The input of ``team_board_list``.

    Attributes
    ----------
    session : str
        The session.
    state : str
        Only the items in this state; any when ``""``.
    assignee : str
        Only the items assigned to this member, by its name or its id; any when ``""``.
    label : str
        Only the items with this label; any when ``""``.
    after : int
        The cursor of the read before; 0 for the first.
    """

    state: Literal["", "blocked", "ready", "in_progress", "done"] = ""
    assignee: str = Field(default="", max_length=64)
    label: str = Field(default="", max_length=40)
    after: int = Field(default=0, ge=0)


class ItemOut(_Out):
    """
    An item, as a caller reads it.

    Attributes
    ----------
    item_id : str
        Its id.
    seq : int
        Its place on the board.
    title : str
        What is to be done, in a line.
    text : str
        What is to be done, quoted under its provenance when another
        participant wrote it.
    state : str
        ``blocked``, ``ready``, ``in_progress`` or ``done``.
    assignee : str
        The ULID of the member it is meant for, ``""`` for none.
    holder : str
        The ULID of the member that holds it, ``""`` for none.
    blocked_by : list of str
        The ids of the items it waits for.
    labels : list of str
        Its labels.
    by : str
        Who made it, as the session shows them.
    outcome : str
        How it ended, ``""`` before.
    result : str
        What it was ended with.
    note : str
        Who held it before it was given back.
    lease_s : int
        For its holder: the seconds its lease has left.
    waits_for : str
        Who its holder waits for, while its lease does not run; ``""`` for nobody.
    """

    item_id: str
    seq: int
    title: str
    text: str = ""
    state: ItemState
    assignee: str = ""
    holder: str = ""
    blocked_by: List[str] = Field(default_factory=list)
    labels: List[str] = Field(default_factory=list)
    by: str = ""
    outcome: Literal["", "done", "released", "cancelled"] = ""
    result: str = ""
    note: str = ""
    lease_s: int = 0
    waits_for: str = ""


class BoardListOut(_Out):
    """
    The output of ``team_board_list``.

    Attributes
    ----------
    items : list of ItemOut
        The items, oldest first, `contract.BOARD_ROWS` at most.
    cursor : int
        What the next read is asked after.
    more : bool
        Whether there is more to read.
    """

    items: List[ItemOut]
    cursor: int
    more: bool = False


class BoardAddIn(_In):
    """
    The input of ``team_board_add``.

    No field says the item's creator, its chain or the person it runs for:
    the server writes them.

    Attributes
    ----------
    session : str
        The session.
    title : str
        What is to be done, in a line.
    text : str
        What is to be done.
    assignee : str
        The member it is meant for, by its name or its id; ``""``: any
        member takes it.
    blocked_by : tuple of str
        The ids of the items it waits for.
    labels : tuple of str
        Its labels.
    for_item : str
        For an agent that adds it while it works on an item it holds: that
        item's id. Without it, the agent adds it for the message it answers.
    message_id : str
        For a person: the message the item came from, ``""`` for none.
    """

    title: str = Field(min_length=1, max_length=BOARD_TITLE_CHARS)
    text: str = ""
    assignee: str = Field(default="", max_length=64)
    blocked_by: Tuple[str, ...] = ()
    labels: Tuple[str, ...] = ()
    for_item: str = Field(default="", max_length=64)
    message_id: str = Field(default="", max_length=64)


class BoardTakeIn(_In):
    """
    The input of ``team_board_take``.

    Attributes
    ----------
    session : str
        The session.
    item_id : str
        The item.
    """

    item_id: str = Field(min_length=1, max_length=64)


class BoardUpdateIn(_In):
    """
    The input of ``team_board_update``.

    A field left out changes nothing. With none, the holder renews its lease.

    Attributes
    ----------
    session : str
        The session.
    item_id : str
        The item.
    text : str or None
        For its holder: its new text.
    labels : tuple of str or None
        For its holder: its new labels.
    blocked_by : tuple of str or None
        For its holder: the items it waits for now.
    assignee : str or None
        For its creator, or a person who writes in the session: the member
        it is meant for now, by its name or its id; ``""`` for none.
    """

    item_id: str = Field(min_length=1, max_length=64)
    text: Optional[str] = None
    labels: Optional[Tuple[str, ...]] = None
    blocked_by: Optional[Tuple[str, ...]] = None
    assignee: Optional[str] = Field(default=None, max_length=64)


class BoardFinishIn(_In):
    """
    The input of ``team_board_finish``.

    Attributes
    ----------
    session : str
        The session.
    item_id : str
        The item.
    outcome : Outcome
        ``done``, ``released`` (given back, ``ready`` again) or ``cancelled``.
    result : str
        What it is ended with: posted as an answer to the message the item
        came from when it is ``done``.
    """

    item_id: str = Field(min_length=1, max_length=64)
    outcome: Outcome = "done"
    result: str = ""


# --- what every board tool checks --------------------------------------------------------------


def _board(team: Team) -> BoardStore:
    """The board's store, or the refusal of a server that serves none."""
    if team.board is None:
        raise TeamRefused(NO_BOARD, "no_board")
    found: BoardStore = team.board
    return found


def _enter(team: Team, caller: Caller, tool: str, address: str, *, write: bool) -> str:
    """Let a caller in, reading nothing: a member under its invite, or a person of the session.

    Returns the ULID of the agent that calls, ``""`` for a person.
    """
    _scope(caller, tool)
    _board(team)
    if caller.agent_uid:
        _member_only(team, caller, tool, address)
        return caller.agent_uid.upper()
    if write and not caller.writes:
        raise TeamRefused(NOT_WRITTEN, "not_written")
    if not write and not caller.reads:
        raise TeamRefused(NOT_READ, "not_read")
    return ""


def _labelled(labels: Sequence[str]) -> Tuple[str, ...]:
    """The labels of an item, each once; the refusal of too many."""
    kept = tuple(dict.fromkeys(label.strip()[:40] for label in labels if label.strip()))
    if len(kept) > BOARD_LABELS:
        raise TeamRefused(TOO_MANY_LABELS, "labels")
    return kept


def _texted(text: str) -> str:
    """A text of an item, or the refusal of one too long: nothing is cut."""
    if len(text) > MAX_POST_CHARS:
        raise TeamRefused(TOO_LONG.format(most=MAX_POST_CHARS, said=len(text)), "too_long")
    return text


def _outsider(caller: Caller, record: SessionRecord) -> bool:
    """Whether the caller is an agent run as another account than the session."""
    return bool(caller.agent_uid) and not same_account(record.runs_as, caller.runs_as)


async def _open(
    team: Team, caller: Caller, address: str, item_id: str
) -> Tuple[SessionRecord, Item]:
    """The session and one item of its board, as the caller sees it.

    Refuses a session or an item that is none, and an item a member of
    another account is not assigned: for it, the item does not exist.
    """
    record, item = await asyncio.gather(
        team.store.session(address, caller), _board(team).item(item_id.strip())
    )
    if record is None:
        raise TeamRefused(NO_SESSION, "no_session")
    if item is None or item.session != address:
        raise TeamRefused(NO_ITEM, "no_item")
    if _outsider(caller, record) and item.assignee != caller.agent_uid.upper():
        raise TeamRefused(NO_ITEM, "no_item")
    return record, item


def _shown(team: Team, item: Item, caller: Caller, now: float) -> ItemOut:
    """An item as a caller reads it: its text quoted for an agent that neither made nor holds it."""
    me = caller.agent_uid.upper()
    text = item.text
    if text and me and me not in (item.creator_agent, item.holder):
        text = quoted_turn(item.author, text, [], redact=team.redact)
    lease = 0
    if me and item.holder == me:
        lease = int(item.lease_until - now if item.lease_until else item.lease_left)
    return ItemOut(
        item_id=item.id,
        seq=item.seq,
        title=item.title,
        text=text,
        state=item.state,
        assignee=item.assignee,
        holder=item.holder,
        blocked_by=list(item.blocked_by),
        labels=list(item.labels),
        by=_by(item.author),
        outcome=item.outcome,
        result=item.result,
        note=item.note,
        lease_s=max(0, lease),
        waits_for=item.waits_for,
    )


async def _blockers(team: Team, item_id: str, address: str, ids: Sequence[str]) -> List[Item]:
    """The items an item is said to wait for, checked: of its board, not itself, none cancelled."""
    wanted = tuple(dict.fromkeys(blocker.strip() for blocker in ids if blocker.strip()))
    if len(wanted) > BOARD_BLOCKED_BY:
        raise TeamRefused(TOO_MANY_BLOCKERS, "blockers")
    if item_id in wanted:
        raise TeamRefused(CYCLE, "cycle")
    if not wanted:
        return []
    found = await _board(team).items(wanted)
    if len(found) != len(wanted) or any(blocker.session != address for blocker in found):
        raise TeamRefused(NO_ITEM, "no_item")
    if any(blocker.state == "done" and blocker.outcome != "done" for blocker in found):
        raise TeamRefused(BLOCKER_CANCELLED, "cancelled")
    return found


async def _circle(team: Team, item_id: str, blockers: Sequence[Item]) -> None:
    """Refuse a wait that comes back to the item: a walk a level at a time, bounded."""
    board = _board(team)
    seen = {blocker.id for blocker in blockers}
    level = [blocker for blocker in blockers if blocker.open]
    while level:
        ahead = dict.fromkeys(
            waited for blocker in level for waited in blocker.blocked_by if waited not in seen
        )
        if item_id in ahead:
            raise TeamRefused(CYCLE, "cycle")
        seen.update(ahead)
        if len(seen) > BOARD_OPEN_ITEMS:
            raise TeamRefused(TOO_DEEP, "too_deep")
        level = [found for found in await board.items(list(ahead)) if found.open] if ahead else []


# --- who is told -------------------------------------------------------------------------------


async def _hand(
    team: Team, record: SessionRecord, item: Item, by: str, caller: Optional[Caller]
) -> bool:
    """Hand an item to the member that has to act on it, as a message is handed.

    Its assignee when it is ready, its holder when it kept it while it
    waited. Nobody for an item with neither, and nobody when the act is
    that member's own. A native agent that is away is handed nothing: the
    item waits for its next wait. An assignee that is told has
    `BOARD_LEASE_S` to take the item (`Item.take_by`, `not_taken`). In
    session mode the turn takes its place in the session's order.
    """
    to = item.holder or item.assignee
    if not to or to == by:
        return False
    member = await team.store.member(record.address, to, caller)
    if member is None:
        return False
    now = team.now()
    if member.reach == "attached" and not _present(team, record.address, member, now):
        # Its next wait reads what waited: kept in memory, no wait asks for nothing.
        team.presence.guard(record.address, to).something_waits()
        return False
    hop = item.hop_for(to)
    try:
        request = await _deliver(
            team,
            record,
            member,
            sender=f"board:{item.id}",
            author=item.author,
            text=READY_TEXT.format(title=item.title, item_id=item.id),
            # One turn each time it becomes ready: handed again, it is claimed once.
            message_id=hashlib.sha256(f"board|{item.id}|{item.updated}".encode()).hexdigest()[:32],
            chain=item.runs_in(to),
            # An item an agent made for another agent counts on the chain's person, as a hop does.
            person=item.person if hop else "",
            kind=EVENT_ITEM_READY,
            about={"item_id": item.id},
            by=by,
            runs_for=item.person,
            caller=caller,
        )
    except TeamRefused as refused:
        team.deliverer.refuse(record.address, item.creator, refused.sentence)
        if member.reach == "attached":
            # Not handed over (too many wait for it): its next wait asks again.
            team.presence.guard(record.address, to).something_waits()
        return False
    if item.told == request.id:
        # Handed before, for the same time it became ready: its time to take it stands.
        return True
    # Its assignee has the lease time to take it; a holder that kept it has it already.
    take_by = 0.0 if item.holder else now + BOARD_LEASE_S
    await _board(team).change(item.id, {}, told=request.id, take_by=take_by)
    return True


async def _untold(
    team: Team, record: Optional[SessionRecord], item: Item, caller: Optional[Caller]
) -> None:
    """Refuse the turn that told an item's assignee, when it has not started.

    For an item told and not taken (``item`` as it was before the change)
    that is no longer that assignee's. A turn in line for a shared
    session's place, or kept for the wait of a native agent, never starts;
    when it held the session's place, the first turn in line has it. A
    turn that started finishes. One keyed read, and nothing more for a
    turn that started or ended.
    """
    if not item.told or item.holder:
        return
    request = await team.store.request(item.told)
    if request is None or request.state in ("answered", "refused"):
        return
    if not request.in_line and request.state != "delivered":
        return
    marked = await team.store.mark(
        request.id,
        state="refused",
        refusal=NO_LONGER_ASSIGNED,
        deadline=team.now() + HANDOVER_S,
    )
    if record is not None and not request.in_line:
        await _next(team, record, marked or request, caller)


async def _tell_ready(
    team: Team, record: SessionRecord, items: Sequence[Item], by: str, caller: Optional[Caller]
) -> None:
    """Hand the items that became ready to who acts on them.

    In session mode they run one after the other: the first is handed, and
    each other when the item before it ends.
    """
    acted = sorted((item for item in items if item.holder or item.assignee), key=lambda i: i.seq)
    if not acted:
        return
    if record.mode == SESSION_MODE and len(acted) > 1:
        first = acted[0]
        await _board(team).change(first.id, {}, then=first.then + tuple(i.id for i in acted[1:]))
        acted = [first]
    await asyncio.gather(*(_hand(team, record, item, by, caller) for item in acted))


async def _then(team: Team, record: SessionRecord, item: Item, caller: Optional[Caller]) -> None:
    """In session mode, hand the item that runs after one that ended."""
    order = list(item.then)
    if not order:
        return
    board = _board(team)
    await board.change(item.id, {}, then=())
    while order:
        following = await board.item(order.pop(0))
        if following is None or following.state != "ready" or not following.assignee:
            continue
        if order:
            following = (
                await board.change(following.id, {}, then=following.then + tuple(order))
            ) or following
        await _hand(team, record, following, "", caller)
        return


async def hand_ready(team: Team, session: str, agent_uid: str, caller: Optional[Caller]) -> int:
    """
    Hand a native agent the ready items that waited while it was away.

    Called where the agent opens a wait after it was away
    (`tools.team_wait`): never on the wait of a member that was present
    all along. One bounded read of the ready items assigned to it; nothing
    more when none waited.

    Parameters
    ----------
    team : Team
        What the server gives.
    session : str
        The session.
    agent_uid : str
        The agent that waits.
    caller : Caller or None
        The agent, as the server verified it for its wait.

    Returns
    -------
    int
        How many items were handed over.
    """
    address = _address(session)
    waited = [
        item
        for item in await _board(team).list(
            address, state="ready", assignee=agent_uid, limit=QUEUED_MENTIONS + 1
        )
        if not item.told
    ]
    if not waited:
        return 0
    record = await team.store.session(address, caller)
    if record is None:
        return 0
    return sum([await _hand(team, record, item, "", caller) for item in waited])


async def _creator_told(team: Team, kind: Any, item: Item, by: str, data: Dict[str, Any]) -> None:
    """Tell an item's creator: the agent that made it, or the person, through their app."""
    if by and item.creator_agent == by:
        return
    await _tell(
        team,
        TeamEvent(
            type=kind,
            session=item.session,
            id=f"{kind}:{item.id}:{data.get('cancelled', '')}",
            to=item.creator_agent,
            person=item.creator_person,
            by=by,
            data=data,
        ),
    )


async def _give_back(team: Team, item: Item, now: float, note: str, **more: Any) -> Optional[Item]:
    """Give an item back: no holder, ``ready`` again (``blocked`` while it still waits)."""
    return await _board(team).change(
        item.id,
        {"holder": item.holder, "state": item.state},
        state="blocked" if item.state == "blocked" else "ready",
        holder="",
        told="",
        take_by=0.0,
        lease_until=0.0,
        lease_left=0.0,
        waits_for="",
        warned=0.0,
        note=note,
        updated=now,
        **more,
    )


async def _lapsed(team: Team, item: Item, now: float, caller: Optional[Caller]) -> bool:
    """Give back an item whose holder's lease ended, and hand it to its assignee: whether it was."""
    if not item.holder or not item.lease_until or item.waits_for or now < item.lease_until:
        return False
    record, member = await asyncio.gather(
        team.store.session(item.session, caller),
        team.store.member(item.session, item.holder, caller),
    )
    name = f"@{_typed(member)}" if member is not None else item.holder
    given = await _give_back(team, item, now, LEASE_NOTE.format(name=name), held_before=item.holder)
    if given is None:
        return False
    if record is not None:
        after: List[Awaitable[Any]] = [_then(team, record, given, caller)]
        if given.state == "ready":
            # Its assignee is told again, the one that lost it included: it is ready.
            after.append(_tell_ready(team, record, [given], "", caller))
        await asyncio.gather(*after)
    return True


async def _holds(team: Team, item: Item, me: str, now: float, caller: Caller) -> None:
    """Refuse a caller that does not hold an item, or whose lease on it ended."""
    if item.holder != me:
        if item.held_before == me:
            raise TeamRefused(LEASE_ENDED, "lease_ended")
        raise TeamRefused(NOT_HOLDER, "not_holder")
    if await _lapsed(team, item, now, caller):
        raise TeamRefused(LEASE_ENDED, "lease_ended")


# --- team_board_list ---------------------------------------------------------------------------


async def team_board_list(team: Team, caller: Caller, said: BoardListIn) -> BoardListOut:
    """
    Say the items of a session's board, by state, assignee or label.

    One bounded query after a cursor, `contract.BOARD_ROWS` a page. A
    member of another account than the session's is given the items
    assigned to it and no other. An item's text is quoted under its
    provenance when another participant wrote it.

    Parameters
    ----------
    team : Team
        What the server gives.
    caller : Caller
        Who calls, as the server verified it.
    said : BoardListIn
        The session, what to keep, and the cursor to read on from.

    Returns
    -------
    BoardListOut
        The items and the cursor of the next read.

    Raises
    ------
    TeamRefused
        The scope, a caller that is no member, that no invite lets in or
        that does not read the session, or an assignee that is no member.
    """
    address = _address(said.session)
    me = _enter(team, caller, BOARD_LIST, address, write=False)
    named = said.assignee.strip()
    record, member = await asyncio.gather(
        team.store.session(address, caller),
        _find(team, address, named, caller) if named else asyncio.sleep(0),
    )
    if record is None:
        raise TeamRefused(NO_SESSION, "no_session")
    if named and member is None:
        raise TeamRefused(NO_MEMBER.format(name=named.lstrip("@")), "no_member")
    assignee = member.agent_uid if member is not None else ""
    if _outsider(caller, record):
        if assignee and assignee != me:
            return BoardListOut(items=[], cursor=said.after)
        assignee = me
    found = await _board(team).list(
        address,
        state=said.state,
        assignee=assignee,
        label=said.label.strip(),
        after=said.after,
        limit=BOARD_ROWS + 1,
    )
    more = len(found) > BOARD_ROWS
    found = found[:BOARD_ROWS]
    now = team.now()
    return BoardListOut(
        items=[_shown(team, item, caller, now) for item in found],
        cursor=found[-1].seq if found else said.after,
        more=more,
    )


# --- team_board_add ----------------------------------------------------------------------------


class _Turn:
    """The turn a person started in which an item is added: who it runs for."""

    __slots__ = ("chain", "message_id", "person")

    def __init__(self, person: str, chain: Optional[Chain], message_id: str) -> None:
        self.person = person
        self.chain = chain
        self.message_id = message_id


async def _turn_of(
    team: Team, caller: Caller, me: str, address: str, for_item: str, now: float
) -> _Turn:
    """The turn an agent adds an item in: the message it answers, or an item it holds."""
    if for_item:
        _, source = await _open(team, caller, address, for_item)
        await _holds(team, source, me, now, caller)
        return _Turn(source.person, source.runs_in(me), source.message_id)
    answered = await team.store.open_request(address, me)
    # A wake-up's turn holds no message of a person: it adds no item.
    person = _runs_for(answered) if answered is not None and answered.state == "read" else ""
    if answered is None or not person:
        raise TeamRefused(ADD_NEEDS_A_PERSON, "no_person")
    return _Turn(person, answered.chain, answered.message_id)


def _hop(caller: Caller, record: SessionRecord, member: Member, chain: Optional[Chain]) -> None:
    """Refuse an item an agent assigns to another agent outside the bounds of its chain.

    Its hops, the same account and the mode are decided here; its turn is
    counted, and a chain that was stopped refused, where the item is
    handed (`tools._deliver`), in one step.
    """
    decided = chains.decide(
        chain,
        asker=caller.runs_as,
        asked=member.runs_as,
        mode=record.mode,
        turns=0,
        name=member.mention,
    )
    if not decided.allow or chain is None:
        raise TeamRefused(decided.sentence or chains.NO_CHAIN, decided.why or "no_chain")


def _person_assigns(record: SessionRecord, member: Member) -> None:
    """In session mode, refuse an assignee that may be no member of the shared session."""
    if record.mode != SESSION_MODE:
        return
    joined = may_join(
        record.runs_as, member.runs_as, name=member.mention, invited=member.sponsor is not None
    )
    if not joined.allow:
        raise TeamRefused(joined.sentence, joined.why)


async def team_board_add(team: Team, caller: Caller, said: BoardAddIn) -> ItemOut:
    """
    Add an item to a session's board.

    From a person who writes in the session: under their limit per minute,
    as a message. From an agent: only in a turn a person started (while it
    answers a message, or for an item it holds), and the item runs for
    that person. An item an agent assigns to another agent is a hop of
    that person's chain: within its hops and its turns, to an agent of its
    own account, and never in session mode. The item's assignee is handed
    it when it is ready, alone; an item with no assignee wakes nobody.

    Parameters
    ----------
    team : Team
        What the server gives.
    caller : Caller
        Who calls, as the server verified it.
    said : BoardAddIn
        The session and the item.

    Returns
    -------
    ItemOut
        The item, with its id and its state: ``blocked`` while what it
        waits for is not done, ``ready`` otherwise.

    Raises
    ------
    TeamRefused
        The scope, the caller, its invite, a text too long, too many
        labels or items waited for, an item waited for that is none or was
        cancelled, an assignee that is no member, an agent outside a turn
        a person started, a chain's bounds, another account, session mode,
        too many a minute, or a board that is full.
    """
    address = _address(said.session)
    me = _enter(team, caller, BOARD_ADD, address, write=True)
    text = team.redact(_texted(said.text))
    labels = _labelled(said.labels)
    now = team.now()
    item_id = team.new_id()
    named = said.assignee.strip()
    record, member, blockers = await asyncio.gather(
        team.store.session(address, caller),
        _find(team, address, named, caller) if named else asyncio.sleep(0),
        _blockers(team, item_id, address, said.blocked_by),
    )
    if record is None:
        raise TeamRefused(NO_SESSION, "no_session")
    if named and member is None:
        raise TeamRefused(NO_MEMBER.format(name=named.lstrip("@")), "no_member")
    rate = None
    if me:
        if _outsider(caller, record):
            # It sees no item but its own: it adds none to a board it does not read.
            raise TeamRefused(ADD_NEEDS_A_PERSON, "other_account")
        turn = await _turn_of(team, caller, me, address, said.for_item.strip(), now)
        if member is not None and member.agent_uid != me:
            _hop(caller, record, member, turn.chain)
    else:
        rate = _rate(team, caller.person_uid, now)
        if member is not None:
            _person_assigns(record, member)
        turn = _Turn(
            caller.person_uid,
            Chain.started(item_id, caller.person_uid) if record.mode == TEAM_MODE else None,
            said.message_id.strip(),
        )
    added = await _board(team).add(
        Item(
            id=item_id,
            session=address,
            title=team.redact(" ".join(said.title.split())),
            text=text,
            state="ready" if all(blocker.ended_well for blocker in blockers) else "blocked",
            assignee=member.agent_uid if member is not None else "",
            blocked_by=tuple(blocker.id for blocker in blockers),
            labels=labels,
            message_id=turn.message_id,
            chain=turn.chain,
            person=turn.person,
            creator=caller.key,
            creator_agent=me,
            creator_person="" if me else caller.person_uid,
            author=caller.author(address),
            created=now,
            updated=now,
        ),
        most_open=BOARD_OPEN_ITEMS,
    )
    if added is None:
        raise TeamRefused(BOARD_FULL, "full")
    if rate is not None:
        rate.admit(now)
    if added.state == "ready":
        await _tell_ready(team, record, [added], me, caller)
    return _shown(team, added, caller, now)


# --- team_board_take ---------------------------------------------------------------------------


async def team_board_take(team: Team, caller: Caller, said: BoardTakeIn) -> ItemOut:
    """
    Take a ready item: the caller is its holder, and the item is in progress.

    One write that holds only when the item is still ready and held by
    nobody: of two members that take it at once, one has it. The lease
    runs from now.

    Parameters
    ----------
    team : Team
        What the server gives.
    caller : Caller
        Who calls, as the server verified it.
    said : BoardTakeIn
        The session and the item.

    Returns
    -------
    ItemOut
        The item, with the seconds of the caller's lease.

    Raises
    ------
    TeamRefused
        The scope, a caller that is no member or that no invite lets in, an
        item that is none (or not assigned to a caller run as another
        account than the session), not ready, or assigned to another member.
    """
    address = _address(said.session)
    me = _enter(team, caller, BOARD_TAKE, address, write=True)
    if not me:
        raise TeamRefused(ONLY_A_MEMBER_TAKES, "not_a_member")
    _, item = await _open(team, caller, address, said.item_id)
    if item.state != "ready":
        raise TeamRefused(NOT_READY.format(state=item.state.replace("_", " ")), "not_ready")
    if item.assignee and item.assignee != me:
        raise TeamRefused(ASSIGNED_TO_ANOTHER, "assigned")
    now = team.now()
    taken = await _board(team).change(
        item.id,
        {"state": "ready", "holder": ""},
        state="in_progress",
        holder=me,
        take_by=0.0,
        lease_until=now + BOARD_LEASE_S,
        lease_left=0.0,
        warned=0.0,
        outcome="",
        updated=now,
    )
    if taken is None:
        raise TeamRefused(NOT_READY.format(state="taken"), "not_ready")
    return _shown(team, taken, caller, now)


# --- team_board_update -------------------------------------------------------------------------


async def _assign(
    team: Team, caller: Caller, me: str, record: SessionRecord, item: Item, to: str, now: float
) -> Dict[str, Any]:
    """What changing an item's assignee writes: by its creator, or a person, under their bounds."""
    if me and item.creator_agent != me:
        raise TeamRefused(NOT_CREATOR, "not_creator")
    if not to.strip():
        return {"assignee": "", "told": "", "take_by": 0.0}
    member = await _find(team, record.address, to, caller)
    if member is None:
        raise TeamRefused(NO_MEMBER.format(name=to.lstrip("@")), "no_member")
    if not me:
        rate = _rate(team, caller.person_uid, now)
        _person_assigns(record, member)
        if rate is not None:
            rate.admit(now)
    elif member.agent_uid != me:
        _hop(caller, record, member, item.chain)
    if member.agent_uid == item.assignee:
        # Assigned to the member it is assigned to: what it was told and its time to take stand.
        return {"assignee": member.agent_uid}
    return {"assignee": member.agent_uid, "told": "", "take_by": 0.0}


async def _held_changes(team: Team, item: Item, said: BoardUpdateIn, now: float) -> Dict[str, Any]:
    """What its holder's update writes: its lease renewed, and what it changed of the item."""
    changes: Dict[str, Any] = {"warned": 0.0}
    if said.text is not None:
        changes["text"] = team.redact(_texted(said.text))
    if said.labels is not None:
        changes["labels"] = _labelled(said.labels)
    waits = item.state == "blocked"
    if said.blocked_by is not None:
        blockers = await _blockers(team, item.id, item.session, said.blocked_by)
        await _circle(team, item.id, blockers)
        changes["blocked_by"] = tuple(blocker.id for blocker in blockers)
        waits = not all(blocker.ended_well for blocker in blockers)
    if waits:
        # Its holder keeps it; the lease does not run while it waits for other items.
        changes.update(state="blocked", lease_until=0.0, lease_left=float(BOARD_LEASE_S))
    elif not item.waits_for:
        changes.update(state="in_progress", lease_until=now + BOARD_LEASE_S, lease_left=0.0)
    return changes


async def team_board_update(team: Team, caller: Caller, said: BoardUpdateIn) -> ItemOut:
    """
    Renew a lease, or change an item.

    Its holder renews its lease with each call, and changes its text, its
    labels and the items it waits for: an item that waits again is
    ``blocked``, its holder keeps it, and its lease does not run meanwhile.
    Its creator, or a person who writes in the session, changes its
    assignee, under the bounds of a message: a person's limit per minute,
    and for an agent a hop of the chain the item was made in. It is not a
    post: it counts against no post limit.

    Parameters
    ----------
    team : Team
        What the server gives.
    caller : Caller
        Who calls, as the server verified it.
    said : BoardUpdateIn
        The session, the item and what changes.

    Returns
    -------
    ItemOut
        The item as it is then.

    Raises
    ------
    TeamRefused
        The scope, the caller, its invite, an item that is none or done, a
        caller that does not hold it or whose lease ended, a wait that
        comes back to the item, an assignee changed by an agent that did
        not make the item, or what ``team_board_add`` refuses of an assignee.
    """
    address = _address(said.session)
    me = _enter(team, caller, BOARD_UPDATE, address, write=True)
    record, item = await _open(team, caller, address, said.item_id)
    if item.state == "done":
        raise TeamRefused(ALREADY_DONE, "done")
    now = team.now()
    changes: Dict[str, Any] = {"updated": now}
    edits = (said.text, said.labels, said.blocked_by) != (None, None, None)
    # Its holder's call renews the lease; a call that only assigns is its creator's or a person's.
    if said.assignee is None or edits or (bool(me) and item.holder == me):
        if not me:
            raise TeamRefused(NOT_HOLDER, "not_holder")
        await _holds(team, item, me, now, caller)
        changes.update(await _held_changes(team, item, said, now))
    if said.assignee is not None:
        changes.update(await _assign(team, caller, me, record, item, said.assignee, now))
    changed = await _board(team).change(
        item.id, {"state": item.state, "holder": item.holder}, **changes
    )
    if changed is None:
        raise TeamRefused(NO_ITEM, "changed")
    if said.assignee is not None and changed.assignee != item.assignee:
        # The turn that told the assignee it had, not started yet, never starts it.
        await _untold(team, record, item, caller)
        if changed.state == "ready":
            await _tell_ready(team, record, [changed], me, caller)
    return _shown(team, changed, caller, now)


# --- team_board_finish -------------------------------------------------------------------------


async def _unblock(
    team: Team, record: SessionRecord, item: Item, by: str, now: float, caller: Optional[Caller]
) -> None:
    """Make ready the items that waited for one that is done and wait for nothing else.

    Reads the items that list it, and what those still wait for in one
    keyed read: never the board.
    """
    board = _board(team)
    waiting = [
        held
        for held in await board.waiting_on(item.id, BOARD_OPEN_ITEMS)
        if held.state == "blocked"
    ]
    if not waiting:
        return
    others = dict.fromkeys(
        blocker for held in waiting for blocker in held.blocked_by if blocker != item.id
    )
    done = {item.id}
    if others:
        done.update(found.id for found in await board.items(list(others)) if found.ended_well)
    ready: List[Item] = []
    for held in waiting:
        if not all(blocker in done for blocker in held.blocked_by):
            continue
        if held.holder:
            # Its holder kept it while it waited: its lease runs again, whole.
            freed = await board.change(
                held.id,
                {"state": "blocked", "holder": held.holder},
                state="in_progress",
                lease_until=now + BOARD_LEASE_S,
                lease_left=0.0,
                warned=0.0,
                updated=now,
            )
        else:
            freed = await board.change(
                held.id,
                {"state": "blocked", "holder": ""},
                state="ready",
                told="",
                take_by=0.0,
                updated=now,
            )
        if freed is not None:
            ready.append(freed)
    await _tell_ready(team, record, ready, by, caller)


async def _cancelled(team: Team, item: Item, by: str) -> None:
    """Tell the creators of the items that waited for a cancelled one: they wait for ever."""
    waiting = await _board(team).waiting_on(item.id, BOARD_OPEN_ITEMS)
    await asyncio.gather(
        *(
            _creator_told(
                team, EVENT_ITEM_BLOCKED, held, by, {"item_id": held.id, "cancelled": item.id}
            )
            for held in waiting
            if held.open
        )
    )


async def _post_result(
    team: Team, record: SessionRecord, item: Item, author: Dict[str, Any], result: str
) -> None:
    """Post an item's result as an answer to the message it came from."""
    message_id = team.new_id()
    shown = team.deliverer.post(
        record.address,
        author,
        result,
        message_id=message_id,
        reply_to=item.message_id,
        late=False,
        progress=False,
    )
    if record.mode != SESSION_MODE:
        await shown
        return
    appended, _ = await asyncio.gather(
        team.store.append_turn(
            record.address, agent_turn(author, result, (), message_id, item.message_id)
        ),
        shown,
    )
    _fold_when_due(team, record.address, appended.tail_tokens)


async def team_board_finish(team: Team, caller: Caller, said: BoardFinishIn) -> ItemOut:
    """
    End an item with an outcome and a result.

    Its holder ends it: ``done`` (its result is posted as an answer to the
    message it came from, its creator is told, and an item that waited for
    it and waits for nothing else is ready), ``released`` (given back,
    ``ready`` again, with a note of who held it) or ``cancelled`` (its
    creator is told, and the creators of the items that waited for it). A
    person who writes in the session releases or cancels any item. An
    agent whose lease ended is refused: the item was given back, and what
    it did since is not its result.

    Parameters
    ----------
    team : Team
        What the server gives.
    caller : Caller
        Who calls, as the server verified it.
    said : BoardFinishIn
        The session, the item, its outcome and its result.

    Returns
    -------
    ItemOut
        The item as it is then.

    Raises
    ------
    TeamRefused
        The scope, the caller, its invite, a result too long, an item that
        is none or done, an agent that does not hold it or whose lease
        ended, or a person who ends it as done.
    """
    address = _address(said.session)
    me = _enter(team, caller, BOARD_FINISH, address, write=True)
    result = team.redact(_texted(said.result))
    record, item = await _open(team, caller, address, said.item_id)
    if item.state == "done":
        raise TeamRefused(ALREADY_DONE, "done")
    now = team.now()
    if me:
        await _holds(team, item, me, now, caller)
    elif said.outcome == "done":
        raise TeamRefused(PERSON_RELEASES_OR_CANCELS, "not_holder")
    author = caller.author(address)
    if said.outcome == "released":
        ended = await _give_back(
            team, item, now, RELEASED_NOTE.format(name=_by(author)), outcome="released"
        )
    else:
        ended = await _board(team).change(
            item.id,
            {"holder": item.holder, "state": item.state},
            state="done",
            outcome=said.outcome,
            result=result,
            take_by=0.0,
            lease_until=0.0,
            lease_left=0.0,
            waits_for="",
            updated=now,
            finished=now,
        )
    if ended is None:
        raise TeamRefused(NO_ITEM, "changed")
    # Released or cancelled before its assignee took it: the turn that told it never starts.
    await _untold(team, record, item, caller)
    after: List[Awaitable[Any]] = [_then(team, record, ended, caller)]
    if said.outcome == "released":
        if ended.state == "ready":
            after.append(_tell_ready(team, record, [ended], me, caller))
    else:
        after.append(
            _creator_told(
                team,
                EVENT_ITEM_FINISHED,
                ended,
                me,
                {"item_id": ended.id, "outcome": said.outcome},
            )
        )
        if said.outcome == "cancelled":
            after.append(_cancelled(team, ended, me))
        else:
            after.append(_unblock(team, record, ended, me, now, caller))
            if me and ended.message_id and result:
                after.append(_post_result(team, record, ended, author, result))
    await asyncio.gather(*after)
    return _shown(team, ended, caller, now)


# --- what a server calls itself ----------------------------------------------------------------


async def lease_ending(team: Team, item_id: str) -> bool:
    """
    Tell an item's holder that its lease is nearly spent.

    Called by the server `BOARD_LEASE_ENDING_S` before a lease's end, as it
    stands then. The holder is told once per lease: a ``team_board_update`` or a
    progress post renews it, and it is told again before the new end.

    Parameters
    ----------
    team : Team
        What the server gives.
    item_id : str
        The item.

    Returns
    -------
    bool
        Whether the holder was told.
    """
    item = await _board(team).item(item_id)
    if item is None or not item.holder or not item.lease_until or item.waits_for:
        return False
    left = item.lease_until - team.now()
    if left <= 0 or left > BOARD_LEASE_ENDING_S or item.warned == item.lease_until:
        return False
    warned = await _board(team).change(
        item.id, {"holder": item.holder, "lease_until": item.lease_until}, warned=item.lease_until
    )
    if warned is None:
        return False
    await _tell(
        team,
        TeamEvent(
            type=EVENT_LEASE_ENDING,
            session=item.session,
            id=f"{EVENT_LEASE_ENDING}:{item.id}:{int(item.lease_until)}",
            to=item.holder,
            data={"item_id": item.id, "left_s": int(left)},
        ),
    )
    return True


async def lease_lapsed(team: Team, item_id: str) -> bool:
    """
    Give back an item whose holder's lease ended.

    Called by the server at a lease's end, as it stands then. The item is
    ``ready`` again, with a note of who held it, and its assignee is handed
    it. A lease does not end while the item waits for a person's approval.

    Parameters
    ----------
    team : Team
        What the server gives.
    item_id : str
        The item.

    Returns
    -------
    bool
        Whether the item was given back.
    """
    item = await _board(team).item(item_id)
    return item is not None and await _lapsed(team, item, team.now(), None)


async def not_taken(team: Team, item_id: str) -> bool:
    """
    Release an item its assignee was told of and did not take in time.

    Called by the server at the time the item was to be taken by
    (`Item.take_by`: `BOARD_LEASE_S` after its assignee was told), as it
    stands then. The item stays ``ready`` and has no assignee any more: any
    member takes it, the one it was assigned to included. The member, or
    the person, that added it is told once
    (`contract.EVENT_ITEM_RELEASED`). In session mode the assignee of the
    item that was to run after it is handed its own.

    One keyed read of the item, and nothing more for one that was taken,
    assigned again or ended meanwhile. The turn that told the assignee is
    refused when it has not started (`_untold`): it never starts that
    member for an item that is no longer its own.

    Parameters
    ----------
    team : Team
        What the server gives.
    item_id : str
        The item.

    Returns
    -------
    bool
        Whether the item was released.
    """
    item = await _board(team).item(item_id)
    now = team.now()
    if item is None or item.state != "ready" or item.holder or not item.assignee:
        return False
    if not item.take_by or now < item.take_by:
        return False
    record, member = await asyncio.gather(
        team.store.session(item.session, None),
        team.store.member(item.session, item.assignee, None),
    )
    name = f"@{_typed(member)}" if member is not None else item.assignee
    released = await _board(team).change(
        item.id,
        {"state": "ready", "holder": "", "assignee": item.assignee, "take_by": item.take_by},
        assignee="",
        told="",
        take_by=0.0,
        note=NOT_TAKEN_NOTE.format(name=name),
        updated=now,
    )
    if released is None:
        return False
    told = _tell(
        team,
        TeamEvent(
            type=EVENT_ITEM_RELEASED,
            session=item.session,
            # Once each time it was told and not taken: told again, it is the same event.
            id=f"{EVENT_ITEM_RELEASED}:{item.id}:{item.told}",
            to=item.creator_agent,
            person=item.creator_person,
            data={"item_id": item.id, "assignee": item.assignee},
        ),
    )
    # The turn that told it, when it has not started, never starts the member it was for.
    await asyncio.gather(told, _untold(team, record, item, None))
    if record is not None:
        await _then(team, record, released, None)
    return True


async def item_waiting(team: Team, item_id: str, waits_for: str) -> Optional[Item]:
    """
    Stop a lease while its item waits for a person's approval.

    Parameters
    ----------
    team : Team
        What the server gives.
    item_id : str
        The item.
    waits_for : str
        Who has to answer before its holder goes on.

    Returns
    -------
    Item or None
        The item as it is then; ``None`` for one nobody works on.
    """
    item = await _board(team).item(item_id)
    if item is None or not item.holder or item.state != "in_progress":
        return None
    if item.waits_for:
        return await _board(team).change(item.id, {"holder": item.holder}, waits_for=waits_for)
    return await _board(team).change(
        item.id,
        {"holder": item.holder, "lease_until": item.lease_until},
        waits_for=waits_for,
        lease_left=max(0.0, item.lease_until - team.now()),
        lease_until=0.0,
    )


async def item_resumed(team: Team, item_id: str) -> Optional[Item]:
    """
    Run a lease again once the approval its item waited for was answered.

    The holder has what it had left when it stopped.

    Parameters
    ----------
    team : Team
        What the server gives.
    item_id : str
        The item.

    Returns
    -------
    Item or None
        The item as it is then; ``None`` for one that did not wait.
    """
    item = await _board(team).item(item_id)
    if item is None or not item.holder or not item.waits_for:
        return None
    return await _board(team).change(
        item.id,
        {"holder": item.holder, "waits_for": item.waits_for},
        waits_for="",
        lease_until=team.now() + item.lease_left,
        lease_left=0.0,
    )


async def expire_done(team: Team, session: str) -> int:
    """
    Drop the items of a session's board done more than `BOARD_DONE_DAYS` days ago.

    Parameters
    ----------
    team : Team
        What the server gives.
    session : str
        The session.

    Returns
    -------
    int
        How many were dropped.
    """
    return await _board(team).expire(_address(session), team.now() - _DONE_S)
