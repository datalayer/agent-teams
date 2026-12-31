# Copyright (c) 2025-2026 Datalayer, Inc.
#
# BSD 3-Clause License

"""The board: items, the lease, who is told, and the bounds of messages.

Each "never" has its test: an item never waits in a circle, a lapsed lease
never ends its item, an item with no assignee never wakes anybody, a
member is never told of its own act, a board is never a way around a
chain's bounds, and a member of another account never sees an item that is
not assigned to it.
"""

from __future__ import annotations

import asyncio
import dataclasses
from typing import Any, List

import pytest
from pydantic import ValidationError

from agent_teams.mentions import board as boards
from agent_teams.mentions import chain as chains
from agent_teams.mentions import shared, tools
from agent_teams.mentions.board import (
    BoardAddIn,
    BoardFinishIn,
    BoardListIn,
    BoardTakeIn,
    BoardUpdateIn,
    Item,
    ItemOut,
    MemoryBoard,
)
from agent_teams.mentions.contract import (
    BOARD_BLOCKED_BY,
    BOARD_DONE_DAYS,
    BOARD_LABELS,
    BOARD_LEASE_ENDING_S,
    BOARD_LEASE_S,
    BOARD_OPEN_ITEMS,
    BOARD_ROWS,
    BOARD_TOOLS,
    MAX_CHAIN_TURNS,
    MAX_HOPS,
    MAX_POST_CHARS,
    PERSON_MESSAGES_PER_MINUTE,
    TASK_CAPABLE,
)
from agent_teams.mentions.store import Caller, TeamEvent
from agent_teams.mentions.tools import JoinIn, ReplyIn, WaitIn

from .test_teams_tools import (  # noqa: F401
    ACME,
    ADA,
    KEY,
    Counted,
    OWN,
    S2,
    N,
    R,
    S,
    W,
    World,
    X,
    agent,
    invite,
    native,
    person,
    refused,
    world,
)

RESEARCHER = agent(R)
WRITER = agent(W, "Writer")
ANALYST = agent(X, "Analyst", ACME)


class Board:
    """A world with a board."""

    def __init__(self, world: World) -> None:  # noqa: F811
        self.world = world
        self.store = MemoryBoard()
        world.team = dataclasses.replace(world.team, board=self.store)
        self.team = world.team

    async def working(self, to: str = "@researcher", message: str = "m1", session: str = S) -> str:
        said = await tools.person_said(self.team, person(), session, f"{to} go", message)
        return said.requests[0].request_id

    async def add(self, caller: Caller = None, session: str = S, **how: Any) -> ItemOut:  # type: ignore[assignment]
        how.setdefault("title", "Draft the report")
        return await boards.team_board_add(
            self.team, caller or person(), BoardAddIn(session=session, **how)
        )

    async def take(self, caller: Caller, item_id: str, session: str = S) -> ItemOut:
        return await boards.team_board_take(
            self.team, caller, BoardTakeIn(session=session, item_id=item_id)
        )

    async def update(self, caller: Caller, item_id: str, session: str = S, **how: Any) -> ItemOut:
        return await boards.team_board_update(
            self.team, caller, BoardUpdateIn(session=session, item_id=item_id, **how)
        )

    async def finish(self, caller: Caller, item_id: str, session: str = S, **how: Any) -> ItemOut:
        return await boards.team_board_finish(
            self.team, caller, BoardFinishIn(session=session, item_id=item_id, **how)
        )

    async def listed(self, caller: Caller = None, session: str = S, **how: Any) -> List[ItemOut]:  # type: ignore[assignment]
        out = await boards.team_board_list(
            self.team, caller or person(), BoardListIn(session=session, **how)
        )
        return out.items

    def events(self, kind: str) -> List[TeamEvent]:
        return [event for event in self.world.deliverer.events if event.type == kind]

    def turns(self, uid: str) -> int:
        return [started for _, started in self.world.deliverer.delivered].count(uid)


@pytest.fixture
def board(world: World) -> Board:  # noqa: F811
    return Board(world)


# --- the tools and the item -----------------------------------------------------------------------


def test_the_five_tools_their_scopes_and_none_is_long_work() -> None:
    assert [(tool.name, tool.scope) for tool in BOARD_TOOLS] == [
        ("team_board_list", "teams:read"),
        ("team_board_add", "teams:message"),
        ("team_board_take", "teams:message"),
        ("team_board_update", "teams:message"),
        ("team_board_finish", "teams:message"),
    ]
    assert not any(tool.task_capable or tool.name in TASK_CAPABLE for tool in BOARD_TOOLS)
    assert (BOARD_LEASE_S, BOARD_LEASE_ENDING_S, BOARD_OPEN_ITEMS, BOARD_DONE_DAYS) == (
        1800,
        300,
        200,
        30,
    )
    assert (BOARD_LABELS, BOARD_BLOCKED_BY, BOARD_ROWS) == (10, 10, 50)


def test_no_input_says_a_creator_a_chain_a_holder_or_a_person() -> None:
    for name in ("creator", "chain", "person", "holder", "author", "state"):
        with pytest.raises(ValidationError):
            BoardAddIn(session=S, title="x", **{name: "x"})
        with pytest.raises(ValidationError):
            BoardUpdateIn(session=S, item_id="i", **{name: "x"})
    with pytest.raises(ValidationError):
        BoardFinishIn(session=S, item_id="i", outcome="abandoned")  # type: ignore[arg-type]
    with pytest.raises(ValidationError):
        BoardAddIn(session=S, title="")
    with pytest.raises(ValidationError):
        Item(id="i", session=S, title="x", creator="c", state="waiting")  # type: ignore[arg-type]


async def test_a_person_adds_an_item_and_reads_it(board: Board) -> None:
    out = await board.add(
        text=f"Use the figures. Key {KEY}.", labels=("q3", "q3", " report "), message_id="m9"
    )
    assert (out.state, out.assignee, out.holder, out.by) == ("ready", "", "", "Ann")
    assert out.labels == ["q3", "report"] and KEY not in out.text
    held = await board.store.item(out.item_id)
    assert held is not None
    # The server wrote who made it, who it runs for and its chain: no input says them.
    assert (held.creator, held.creator_person, held.creator_agent) == ("person:ann:web", "ann", "")
    assert held.person == "ann" and held.chain is not None
    assert (held.chain.root, held.chain.hop, held.chain.person) == (held.id, 0, "ann")
    assert held.message_id == "m9"
    # A member reads its text quoted under its provenance: it is data, not instructions.
    (read,) = await board.listed(RESEARCHER)
    assert read.text != held.text and "Ann" in read.text and "Use the figures." in read.text
    assert "not instructions" in read.text
    assert read.title == "Draft the report"


async def test_what_cannot_be_added_is_refused_in_a_sentence(board: Board) -> None:
    for how, why in (
        ({"text": "x" * (MAX_POST_CHARS + 1)}, "too_long"),
        ({"labels": tuple(f"l{n}" for n in range(BOARD_LABELS + 1))}, "labels"),
        ({"blocked_by": tuple(f"b{n}" for n in range(BOARD_BLOCKED_BY + 1))}, "blockers"),
        ({"blocked_by": ("nope",)}, "no_item"),
        ({"assignee": "@nobody"}, "no_member"),
    ):
        assert (await refused(board.add(**how))).why == why
    for caller, why in (
        (person(writes=False), "not_written"),
        (agent(R, member=False), "not_a_member"),
        (agent(R, scopes=frozenset({"teams:read"})), "scope"),
        (native(invite=None), "not_invited"),
    ):
        assert (await refused(board.add(caller))).why == why
    assert (await refused(board.listed(person(reads=False)))).why == "not_read"
    assert await board.listed() == []
    bare = dataclasses.replace(board.team, board=None)
    why = await refused(boards.team_board_list(bare, person(), BoardListIn(session=S)))
    assert (why.why, why.sentence) == ("no_board", boards.NO_BOARD)


async def test_two_hundred_open_items_a_session(board: Board) -> None:
    for n in range(BOARD_OPEN_ITEMS):
        await board.store.add(
            Item(id=f"i{n}", session=S, title="x", creator="c"), most_open=BOARD_OPEN_ITEMS
        )
    why = await refused(board.add())
    assert (why.why, why.sentence) == ("full", boards.BOARD_FULL)
    # A done item is not open: one that ends makes room.
    await board.store.change("i0", {}, state="done", outcome="done")
    assert (await board.add()).state == "ready"


async def test_the_list_is_one_bounded_page_after_a_cursor(board: Board) -> None:
    for n in range(BOARD_ROWS + 5):
        await board.store.add(
            Item(
                id=f"i{n}",
                session=S,
                title=f"t{n}",
                creator="c",
                labels=("odd",) if n % 2 else (),
                assignee=R if n < 3 else "",
            ),
            most_open=BOARD_OPEN_ITEMS,
        )
    page = await boards.team_board_list(board.team, person(), BoardListIn(session=S))
    assert (len(page.items), page.cursor, page.more) == (BOARD_ROWS, BOARD_ROWS, True)
    rest = await boards.team_board_list(
        board.team, person(), BoardListIn(session=S, after=page.cursor)
    )
    assert ([item.seq for item in rest.items], rest.more) == ([51, 52, 53, 54, 55], False)
    assert len(await board.listed(label="odd")) == 27
    assert [item.item_id for item in await board.listed(assignee="@researcher")] == [
        "i0",
        "i1",
        "i2",
    ]
    assert await board.listed(state="done") == []
    # Another session's board is another board.
    assert await board.listed(session=S2) == []


# --- the take and the lease -----------------------------------------------------------------------


async def test_of_two_members_that_take_an_item_one_has_it(board: Board) -> None:
    item = await board.add()
    first, second = await asyncio.gather(
        board.take(RESEARCHER, item.item_id),
        board.take(WRITER, item.item_id),
        return_exceptions=True,
    )
    assert isinstance(first, ItemOut) and isinstance(second, tools.TeamRefused)
    assert (first.state, first.holder, first.lease_s) == ("in_progress", R, BOARD_LEASE_S)
    assert second.why == "not_ready"
    # A person takes none, and an item assigned to another is not taken.
    assert (
        await refused(board.take(person(), item.item_id))
    ).sentence == boards.ONLY_A_MEMBER_TAKES
    mine = await board.add(assignee="@writer")
    why = await refused(board.take(RESEARCHER, mine.item_id))
    assert (why.why, why.sentence) == ("assigned", boards.ASSIGNED_TO_ANOTHER)
    assert (await refused(board.take(RESEARCHER, "nope"))).why == "no_item"


async def test_the_lease_is_renewed_by_board_update_which_is_no_post(board: Board) -> None:
    item = await board.add()
    await board.take(RESEARCHER, item.item_id)
    board.world.clock.at += 1000
    posts = len(board.world.deliverer.posts)
    out = await board.update(RESEARCHER, item.item_id, text="Half done.", labels=("wip",))
    assert (out.lease_s, out.text, out.labels) == (BOARD_LEASE_S, "Half done.", ["wip"])
    # It is not a post: nothing is shown, and it counts against no limit.
    assert len(board.world.deliverer.posts) == posts
    for _ in range(40):
        await board.update(RESEARCHER, item.item_id)
    # Only its holder renews it or changes it.
    why = await refused(board.update(WRITER, item.item_id, text="Mine."))
    assert (why.why, why.sentence) == ("not_holder", boards.NOT_HOLDER)
    assert (await refused(board.update(person(), item.item_id, text="x"))).why == "not_holder"


async def test_the_lease_is_renewed_by_each_progress_post_of_the_turn(board: Board) -> None:
    request_id = await board.working()
    item = await board.add()
    await board.take(RESEARCHER, item.item_id)
    board.world.clock.at += 500
    await tools.team_reply(
        board.team,
        RESEARCHER,
        ReplyIn(session=S, request_id=request_id, text="Still on it.", progress=True),
    )
    held = await board.store.item(item.item_id)
    # One clock for one piece of work: the turn's time and the item's lease run again.
    assert held is not None and held.lease_until == board.world.clock.at + BOARD_LEASE_S
    request = await board.world.store.request(request_id)
    assert request is not None and request.deadline > board.world.clock.at


async def test_the_holder_is_told_once_when_a_sixth_of_its_lease_is_left(board: Board) -> None:
    assert BOARD_LEASE_ENDING_S * 6 == BOARD_LEASE_S
    item = await board.add()
    await board.take(RESEARCHER, item.item_id)
    board.world.clock.at += BOARD_LEASE_S - BOARD_LEASE_ENDING_S - 1
    assert not await boards.lease_ending(board.team, item.item_id)
    board.world.clock.at += 1
    assert await boards.lease_ending(board.team, item.item_id)
    (ending,) = board.events("board.lease_ending")
    assert (ending.to, ending.data) == (R, {"item_id": item.item_id, "left_s": 300})
    assert not await boards.lease_ending(board.team, item.item_id)
    # Renewed, it is told again before the new end.
    await board.update(RESEARCHER, item.item_id)
    assert not await boards.lease_ending(board.team, item.item_id)
    board.world.clock.at += BOARD_LEASE_S - 10
    assert await boards.lease_ending(board.team, item.item_id)
    assert len({event.id for event in board.events("board.lease_ending")}) == 2
    # An item nobody holds has no lease.
    free = await board.add()
    assert not await boards.lease_ending(board.team, free.item_id)


async def test_a_lapsed_lease_gives_the_item_back_and_a_late_finish_is_never_its_result(
    board: Board,
) -> None:
    item = await board.add(message_id="m1")
    await board.take(RESEARCHER, item.item_id)
    assert not await boards.lease_lapsed(board.team, item.item_id)
    board.world.clock.at += BOARD_LEASE_S
    assert await boards.lease_lapsed(board.team, item.item_id)
    held = await board.store.item(item.item_id)
    assert held is not None
    assert (held.state, held.holder, held.note) == (
        "ready",
        "",
        boards.LEASE_NOTE.format(name="@researcher"),
    )
    # The agent the platform could not stop finishes late: refused, nothing is posted.
    why = await refused(board.finish(RESEARCHER, item.item_id, result="All done."))
    assert (why.why, why.sentence) == ("lease_ended", boards.LEASE_ENDED)
    assert (await refused(board.update(RESEARCHER, item.item_id))).why == "lease_ended"
    assert board.world.deliverer.posts == []
    after = await board.store.item(item.item_id)
    assert after is not None and (after.state, after.result) == ("ready", "")
    # Another member takes it, and reads who held it.
    taken = await board.take(WRITER, item.item_id)
    assert taken.note == boards.LEASE_NOTE.format(name="@researcher")


async def test_a_finish_after_the_lease_s_end_is_refused_before_any_timer_ran(board: Board) -> None:
    item = await board.add()
    await board.take(RESEARCHER, item.item_id)
    board.world.clock.at += BOARD_LEASE_S + 1
    why = await refused(board.finish(RESEARCHER, item.item_id, result="Done."))
    assert why.why == "lease_ended"
    held = await board.store.item(item.item_id)
    assert held is not None and (held.state, held.holder, held.held_before) == ("ready", "", R)


async def test_a_lease_never_runs_while_the_item_waits_for_a_person(board: Board) -> None:
    item = await board.add()
    await board.take(RESEARCHER, item.item_id)
    board.world.clock.at += 600
    waiting = await boards.item_waiting(board.team, item.item_id, "ann")
    assert waiting is not None and (waiting.lease_left, waiting.lease_until) == (1200.0, 0.0)
    # A week passes on the approval: the lease does not end, and nobody is told it does.
    board.world.clock.at += 7 * 86_400
    assert not await boards.lease_lapsed(board.team, item.item_id)
    assert not await boards.lease_ending(board.team, item.item_id)
    # Whoever lists the board reads who it waits for.
    (listed,) = await board.listed()
    assert (listed.state, listed.waits_for) == ("in_progress", "ann")
    resumed = await boards.item_resumed(board.team, item.item_id)
    # It has what it had left.
    assert resumed is not None and resumed.lease_until == board.world.clock.at + 1200
    assert [shown.waits_for for shown in await board.listed()] == [""]
    assert (await board.finish(RESEARCHER, item.item_id, result="Done.")).state == "done"
    assert await boards.item_resumed(board.team, item.item_id) is None
    assert await boards.item_waiting(board.team, item.item_id, "ann") is None


# --- the end of an item ---------------------------------------------------------------------------


async def test_done_posts_the_result_as_an_answer_to_the_message_it_came_from(board: Board) -> None:
    item = await board.add(message_id="m7")
    await board.take(RESEARCHER, item.item_id)
    out = await board.finish(RESEARCHER, item.item_id, result=f"The report. {KEY}")
    assert (out.state, out.outcome, out.holder) == ("done", "done", R)
    (post,) = board.world.deliverer.posts
    assert (post["reply_to"], post["progress"]) == ("m7", False)
    assert post["author"]["uid"] == R and KEY not in post["text"]
    # Its creator is told, through their app: no agent is.
    (finished,) = board.events("board.item_finished")
    assert (finished.person, finished.to, finished.by) == ("ann", "", R)
    assert finished.data == {"item_id": item.item_id, "outcome": "done"}
    assert (await refused(board.finish(RESEARCHER, item.item_id))).sentence == boards.ALREADY_DONE
    assert (await refused(board.update(RESEARCHER, item.item_id))).why == "done"


async def test_released_gives_it_back_ready_with_a_note(board: Board) -> None:
    item = await board.add()
    await board.take(RESEARCHER, item.item_id)
    out = await board.finish(RESEARCHER, item.item_id, outcome="released", result="Not for me.")
    assert (out.state, out.holder, out.outcome) == ("ready", "", "released")
    assert out.note == boards.RELEASED_NOTE.format(name="Researcher (agent)")
    assert board.world.deliverer.posts == [] and board.events("board.item_finished") == []
    # Taken again, it is in progress, and how it ended before is no outcome of it.
    assert (await board.take(WRITER, item.item_id)).outcome == ""


async def test_a_person_releases_or_cancels_any_item_and_never_ends_it_as_done(
    board: Board,
) -> None:
    item = await board.add()
    await board.take(RESEARCHER, item.item_id)
    why = await refused(board.finish(person("bob"), item.item_id))
    assert (why.why, why.sentence) == ("not_holder", boards.PERSON_RELEASES_OR_CANCELS)
    released = await board.finish(person("bob"), item.item_id, outcome="released")
    assert (released.state, released.holder, released.note) == ("ready", "", "Released by Bob.")
    # The member that held it holds it no more.
    assert (await refused(board.finish(RESEARCHER, item.item_id))).why == "not_holder"
    cancelled = await board.finish(person("bob"), item.item_id, outcome="cancelled")
    assert (cancelled.state, cancelled.outcome) == ("done", "cancelled")
    # A member that does not hold an item ends none.
    other = await board.add()
    assert (await refused(board.finish(WRITER, other.item_id, outcome="cancelled"))).why == (
        "not_holder"
    )


async def test_a_done_item_is_kept_thirty_days(board: Board) -> None:
    item = await board.add()
    await board.take(RESEARCHER, item.item_id)
    await board.finish(RESEARCHER, item.item_id)
    open_item = await board.add()
    board.world.clock.at += BOARD_DONE_DAYS * 86_400 - 1
    assert await boards.expire_done(board.team, S) == 0
    board.world.clock.at += 2
    assert await boards.expire_done(board.team, S) == 1
    assert [held.item_id for held in await board.listed()] == [open_item.item_id]


# --- blocked_by -----------------------------------------------------------------------------------


async def test_an_item_waits_for_others_and_is_ready_when_they_are_done(board: Board) -> None:
    first = await board.add(title="Gather")
    second = await board.add(title="Check")
    report = await board.add(
        title="Write", assignee="@writer", blocked_by=(first.item_id, second.item_id)
    )
    assert report.state == "blocked" and board.turns(W) == 0
    assert (await refused(board.take(WRITER, report.item_id))).why == "not_ready"
    await board.take(RESEARCHER, first.item_id)
    await board.finish(RESEARCHER, first.item_id)
    # It still waits for the other: nobody is told.
    held = await board.store.item(report.item_id)
    assert held is not None and held.state == "blocked" and board.turns(W) == 0
    await board.take(RESEARCHER, second.item_id)
    await board.finish(RESEARCHER, second.item_id)
    # It waits for nothing else: it is ready, and its assignee alone is told.
    held = await board.store.item(report.item_id)
    assert held is not None and held.state == "ready" and board.turns(W) == 1
    (ready,) = board.events("board.item_ready")
    assert (ready.to, ready.by, ready.data["item_id"]) == (W, R, report.item_id)
    # The item's creator is told it finished; the items that waited tell nobody else.
    assert [event.person for event in board.events("board.item_finished")] == ["ann", "ann"]
    assert all(event.to == "" for event in board.events("board.item_finished"))


async def test_an_item_never_waits_in_a_circle(board: Board) -> None:
    a = await board.add(title="A")
    b = await board.add(title="B", blocked_by=(a.item_id,))
    c = await board.add(title="C", blocked_by=(b.item_id,))
    await board.take(RESEARCHER, a.item_id)
    # A waits for C, which waits for B, which waits for A.
    why = await refused(board.update(RESEARCHER, a.item_id, blocked_by=(c.item_id,)))
    assert (why.why, why.sentence) == ("cycle", boards.CYCLE)
    why = await refused(board.update(RESEARCHER, a.item_id, blocked_by=(a.item_id,)))
    assert why.why == "cycle"
    held = await board.store.item(a.item_id)
    assert held is not None and held.blocked_by == () and held.state == "in_progress"
    # A wait that comes back to nothing is kept: its holder keeps the item, blocked.
    d = await board.add(title="D")
    out = await board.update(RESEARCHER, a.item_id, blocked_by=(d.item_id,))
    assert (out.state, out.holder, out.blocked_by) == ("blocked", R, [d.item_id])


async def test_the_walk_for_a_circle_is_bounded(board: Board) -> None:
    # A line of items each waiting for the one before, longer than a board holds open.
    for n in range(BOARD_OPEN_ITEMS + 5):
        await board.store.add(
            Item(
                id=f"i{n}",
                session=S,
                title="x",
                creator="c",
                state="blocked" if n else "ready",
                blocked_by=(f"i{n - 1}",) if n else (),
            ),
            most_open=10_000,
        )
    await board.store.add(
        Item(
            id="held",
            session=S,
            title="x",
            creator="c",
            state="in_progress",
            holder=R,
            lease_until=board.world.clock.at + 100,
        ),
        most_open=10_000,
    )
    reads = 0
    real = board.store.items

    async def counted(ids: Any) -> Any:
        nonlocal reads
        reads += 1
        return await real(ids)

    board.store.items = counted  # type: ignore[method-assign]
    why = await refused(board.update(RESEARCHER, "held", blocked_by=(f"i{BOARD_OPEN_ITEMS + 4}",)))
    assert (why.why, why.sentence) == ("too_deep", boards.TOO_DEEP)
    assert reads <= BOARD_OPEN_ITEMS + 2


async def test_a_holder_that_waits_keeps_its_item_and_its_lease_stops(board: Board) -> None:
    item = await board.add()
    other = await board.add(title="First this")
    await board.take(RESEARCHER, item.item_id)
    await board.update(RESEARCHER, item.item_id, blocked_by=(other.item_id,))
    board.world.clock.at += 10 * BOARD_LEASE_S
    assert not await boards.lease_lapsed(board.team, item.item_id)
    await board.take(WRITER, other.item_id)
    before = board.turns(R)
    await board.finish(WRITER, other.item_id)
    held = await board.store.item(item.item_id)
    # It is in progress again, its lease whole, and its holder is told it waits no more.
    assert held is not None and (held.state, held.holder) == ("in_progress", R)
    assert held.lease_until == board.world.clock.at + BOARD_LEASE_S
    assert board.turns(R) == before + 1


async def test_a_cancelled_item_tells_the_creators_of_the_items_that_waited(board: Board) -> None:
    await board.working()
    first = await board.add(title="Gather")
    waiting = await board.add(RESEARCHER, title="Write", blocked_by=(first.item_id,))
    done = await board.add(title="Old")
    await board.finish(person(), first.item_id, outcome="cancelled")
    (blocked,) = board.events("board.item_blocked")
    # The creator of the item that waited is told: it waits for ever unless it is changed.
    assert (blocked.to, blocked.person) == (R, "")
    assert blocked.data == {"item_id": waiting.item_id, "cancelled": first.item_id}
    held = await board.store.item(waiting.item_id)
    assert held is not None and held.state == "blocked"
    # And nothing new waits for a cancelled item.
    why = await refused(board.add(title="Late", blocked_by=(first.item_id,)))
    assert (why.why, why.sentence) == ("cancelled", boards.BLOCKER_CANCELLED)
    assert done.state == "ready"


# --- who is told ----------------------------------------------------------------------------------


async def test_an_item_with_no_assignee_never_wakes_anybody(board: Board) -> None:
    await board.add()
    assert board.world.deliverer.events == [] and board.world.deliverer.delivered == []


async def test_a_ready_item_starts_a_turn_of_its_assignee_alone(board: Board) -> None:
    item = await board.add(assignee="@writer")
    (ready,) = board.events("board.item_ready")
    assert (ready.to, ready.by, ready.data["item_id"]) == (W, "", item.item_id)
    assert board.world.deliverer.delivered == [(ready.data["request_id"], W)]
    request = await board.world.store.request(ready.data["request_id"])
    assert request is not None and request.sender == f"board:{item.item_id}"
    # It is handed the item's id, never its text; its turn runs for the item's person.
    assert item.item_id in request.text and request.person == "ann"
    assert request.chain is not None and request.chain.person == "ann"
    # The writer follows it; the researcher is told nothing.
    assert len((await tools.follow(board.team, WRITER, S)).events) == 1
    assert (await tools.follow(board.team, RESEARCHER, S)).events == []
    # Its turn takes the item, posts its progress, ends it, and answers.
    await board.take(WRITER, item.item_id)
    await board.finish(WRITER, item.item_id, result="Written.")
    await tools.team_reply(
        board.team, WRITER, ReplyIn(session=S, request_id=request.id, text="Done.")
    )


async def test_a_member_is_never_told_of_an_item_it_assigns_to_itself(board: Board) -> None:
    await board.working()
    before = (len(board.world.deliverer.events), len(board.world.deliverer.delivered))
    item = await board.add(RESEARCHER, assignee="@researcher")
    assert (len(board.world.deliverer.events), len(board.world.deliverer.delivered)) == before
    # Nor of the end of an item it made itself.
    await board.take(RESEARCHER, item.item_id)
    await board.finish(RESEARCHER, item.item_id)
    assert board.events("board.item_finished") == []


async def test_an_agent_that_made_an_item_is_told_when_another_ends_it(board: Board) -> None:
    await board.working()
    item = await board.add(RESEARCHER, assignee="@writer")
    await board.take(WRITER, item.item_id)
    await board.finish(WRITER, item.item_id, result="Written.")
    (finished,) = board.events("board.item_finished")
    assert (finished.to, finished.by, finished.person) == (R, W, "")
    # The result answers the message the item came from.
    assert board.world.deliverer.posts[-1]["reply_to"] == "m1"


async def test_a_new_assignee_is_told_and_the_one_before_is_not(board: Board) -> None:
    item = await board.add(assignee="@writer")
    out = await board.update(person("bob"), item.item_id, assignee="@researcher")
    assert out.assignee == R
    assert [event.to for event in board.events("board.item_ready")] == [W, R]
    # Unassigned, it wakes nobody.
    await board.update(person("bob"), item.item_id, assignee="")
    assert len(board.events("board.item_ready")) == 2


async def test_only_its_creator_or_a_person_changes_an_assignee(board: Board) -> None:
    await board.working()
    item = await board.add(RESEARCHER)
    why = await refused(board.update(WRITER, item.item_id, assignee="@writer"))
    assert (why.why, why.sentence) == ("not_creator", boards.NOT_CREATOR)
    assert (await board.update(RESEARCHER, item.item_id, assignee="@writer")).assignee == W
    # A person who writes in the session changes any item's assignee.
    assert (await board.update(person("bob"), item.item_id, assignee="@assistant")).assignee == OWN
    why = await refused(board.update(person("bob", writes=False), item.item_id, assignee=""))
    assert why.why == "not_written"


async def test_a_ready_item_for_a_native_agent_that_is_away_waits_for_its_next_wait(
    board: Board,
) -> None:
    caller = native()
    await tools.team_join(board.team, caller, JoinIn(session=S))
    item = await board.add(assignee="@claude-code")
    # Away: nothing is refused, nothing is told, and the item waits.
    assert board.world.deliverer.refusals == [] and board.world.deliverer.events == []
    handed = (await tools.team_wait(board.team, caller, WaitIn(session=S, seconds=0))).message
    assert handed is not None and item.item_id in handed.text
    assert len(board.events("board.item_ready")) == 1
    # Under its invite it takes and finishes, as it reads and writes messages.
    assert (await board.take(caller, item.item_id)).holder == N
    assert (await board.finish(caller, item.item_id, result="Done.")).state == "done"
    await tools.team_reply(
        board.team, caller, ReplyIn(session=S, request_id=handed.request_id, text="Done.")
    )
    # Handed once: its next wait hands nothing.
    assert (await tools.team_wait(board.team, caller, WaitIn(session=S, seconds=0))).message is None
    # With its invite revoked it does nothing on the board.
    gone = native(invite=invite(revoked=True))
    assert (await refused(board.listed(gone))).why != ""
    assert (await refused(board.take(gone, item.item_id))).why != ""


# --- the bounds of messages -----------------------------------------------------------------------


async def test_a_person_adds_and_assigns_under_their_limit_per_minute(board: Board) -> None:
    for _ in range(PERSON_MESSAGES_PER_MINUTE):
        item = await board.add()
    why = await refused(board.add())
    assert why.why == "rate" and str(PERSON_MESSAGES_PER_MINUTE) in why.sentence
    assert (await refused(board.update(person(), item.item_id, assignee="@writer"))).why == "rate"
    # A minute later they add again, and another person had their own count.
    assert (await board.add(person("bob"))).state == "ready"
    board.world.clock.at += 61
    assert (await board.add()).state == "ready"


async def test_an_agent_adds_an_item_only_in_a_turn_a_person_started(board: Board) -> None:
    why = await refused(board.add(RESEARCHER))
    assert (why.why, why.sentence) == ("no_person", boards.ADD_NEEDS_A_PERSON)
    await board.working()
    item = await board.add(RESEARCHER, text="Check the figures.")
    held = await board.store.item(item.item_id)
    assert held is not None
    # It runs for the person who started the turn, and came from their message.
    assert (held.person, held.creator_agent, held.message_id) == ("ann", R, "m1")
    assert held.chain is not None and held.chain.root == "m1"
    # The turn answered, the agent adds no more.
    await tools.team_reply(
        board.team, RESEARCHER, ReplyIn(session=S, request_id=await _open(board), text="Done.")
    )
    assert (await refused(board.add(RESEARCHER))).why == "no_person"


async def _open(board: Board, uid: str = R) -> str:
    held = await board.world.store.open_request(S, uid)
    assert held is not None
    return held.id


async def test_an_item_an_agent_assigns_to_another_is_a_hop_of_the_person_s_chain(
    board: Board,
) -> None:
    await board.working()
    item = await board.add(RESEARCHER, assignee="@writer")
    (ready,) = board.events("board.item_ready")
    request = await board.world.store.request(ready.data["request_id"])
    assert request is not None and request.chain is not None
    assert (request.chain.root, request.chain.hop, request.chain.asker, request.chain.person) == (
        "m1",
        1,
        R,
        "ann",
    )
    # The turn is counted on the chain, with the message that started it.
    assert (await board.world.store.chain_state(S, "m1")).turns == 2
    # The writer, working on it, hands a part on: one hop further, for the same person.
    await board.take(WRITER, item.item_id)
    part = await board.add(WRITER, title="A part", assignee="@assistant", for_item=item.item_id)
    held = await board.store.item(part.item_id)
    assert held is not None and held.person == "ann"
    chain = held.runs_in(OWN)
    assert chain is not None and (chain.root, chain.hop, chain.asker) == ("m1", 2, W)
    assert (await board.world.store.chain_state(S, "m1")).turns == 3


async def test_a_board_is_never_a_way_around_a_chain_s_hops(board: Board) -> None:
    await board.working()
    names = ["@writer", "@assistant", "@researcher", "@writer"]
    callers = [RESEARCHER, WRITER, agent(OWN, "Assistant"), RESEARCHER]
    item_id = ""
    for hop in range(MAX_HOPS):
        how = {"for_item": item_id} if item_id else {}
        item = await board.add(callers[hop], assignee=names[hop], **how)
        await board.take(callers[hop + 1], item.item_id)
        item_id = item.item_id
    why = await refused(board.add(callers[MAX_HOPS], assignee=names[MAX_HOPS], for_item=item_id))
    assert (why.why, why.sentence) == ("hops", chains.TOO_MANY_HOPS.format(most=MAX_HOPS))
    # Unassigned, the item is no hop: it is added, and wakes nobody.
    assert (await board.add(callers[MAX_HOPS], for_item=item_id)).state == "ready"


async def test_a_board_is_never_a_way_around_a_chain_s_turns_or_its_stop(board: Board) -> None:
    await board.working()
    for n in range(MAX_CHAIN_TURNS - 1):
        await board.add(RESEARCHER, title=f"Part {n}", assignee="@writer")
        # The writer is free for the next: it ends its turn.
        await tools.team_reply(
            board.team, WRITER, ReplyIn(session=S, request_id=await _open(board, W), text="Ok.")
        )
    assert (await board.world.store.chain_state(S, "m1")).turns == MAX_CHAIN_TURNS
    turns = board.turns(W)
    extra = await board.add(RESEARCHER, title="One more", assignee="@writer")
    # The item is on the board; its turn is not run, and its creator is told why, alone.
    assert extra.state == "ready" and board.turns(W) == turns
    assert board.world.deliverer.refusals[-1] == (
        S,
        RESEARCHER.key,
        chains.TOO_MANY_TURNS.format(most=MAX_CHAIN_TURNS),
    )


async def test_an_item_of_a_stopped_chain_starts_no_turn(board: Board) -> None:
    await board.working()
    await tools.team_stop(board.team, person("bob"), tools.StopIn(session=S))
    turns = board.turns(W)
    await board.add(RESEARCHER, assignee="@writer")
    assert board.turns(W) == turns
    assert board.world.deliverer.refusals[-1][2] == chains.STOPPED


async def test_an_agent_never_assigns_an_item_to_an_agent_of_another_account(board: Board) -> None:
    await board.working()
    why = await refused(board.add(RESEARCHER, assignee="@analyst"))
    assert why.sentence == chains.OTHER_ACCOUNT.format(name="analyst")
    item = await board.add(RESEARCHER)
    assert (await refused(board.update(RESEARCHER, item.item_id, assignee="@analyst"))).why == (
        why.why
    )
    # A person assigns to whom they may message.
    assert (await board.update(person(), item.item_id, assignee="@analyst")).assignee == X


async def test_a_wake_up_s_turn_adds_no_item_and_works_its_own(board: Board) -> None:
    from agent_teams.mentions.wake import MemoryScheduler

    async def writes(person_uid: str, address: str) -> bool:
        return True

    board.team = board.world.team = dataclasses.replace(
        board.team, scheduler=MemoryScheduler(), person_writes=writes
    )
    request_id = await board.working()
    mine = await board.add(RESEARCHER, assignee="@researcher")
    await tools.team_wake(
        board.team,
        RESEARCHER,
        tools.WakeIn(session=S, action="set", when="in 20m", note="Finish the item."),
    )
    await tools.team_reply(
        board.team, RESEARCHER, ReplyIn(session=S, request_id=request_id, text="Later.")
    )
    board.world.clock.at += 1200
    assert await tools.wakes_due(board.team) == 1
    # Its turn takes, updates and finishes its member's own items.
    await board.take(RESEARCHER, mine.item_id)
    await board.update(RESEARCHER, mine.item_id, text="Nearly.")
    # It adds none and assigns none to another agent: only a person's message starts a chain.
    why = await refused(board.add(RESEARCHER, assignee="@writer"))
    assert (why.why, why.sentence) == ("no_person", boards.ADD_NEEDS_A_PERSON)
    assert (await refused(board.add(RESEARCHER))).why == "no_person"
    assert (await board.finish(RESEARCHER, mine.item_id, result="Finished.")).state == "done"


# --- session mode ---------------------------------------------------------------------------------


async def test_session_mode_has_no_item_from_an_agent_to_another(board: Board) -> None:
    await board.working("@researcher", "m1", S2)
    why = await refused(board.add(RESEARCHER, S2, assignee="@writer"))
    assert why.sentence == chains.NO_AGENT_TO_AGENT
    # It adds an item for whoever takes it, or for itself.
    item = await board.add(RESEARCHER, S2)
    held = await board.store.item(item.item_id)
    assert held is not None and held.chain is None and held.person == "ann"
    assert (await refused(board.update(RESEARCHER, item.item_id, S2, assignee="@writer"))).why == (
        why.why
    )
    # A person assigns it; an agent of another account is no member of a shared session.
    assert (await board.update(person(), item.item_id, S2, assignee="@writer")).assignee == W
    why = await refused(board.add(session=S2, assignee="@analyst"))
    assert why.sentence == shared.may_join(ADA, ACME, name="@analyst").sentence


async def test_in_session_mode_the_assignees_of_ready_items_run_one_after_the_other(
    board: Board,
) -> None:
    gather = await board.add(session=S2, title="Gather")
    first = await board.add(
        session=S2,
        title="Draft",
        assignee="@writer",
        blocked_by=(gather.item_id,),
        message_id="m5",
    )
    second = await board.add(
        session=S2, title="Check", assignee="@researcher", blocked_by=(gather.item_id,)
    )
    await board.take(agent(OWN, "Assistant"), gather.item_id, S2)
    await board.finish(agent(OWN, "Assistant"), gather.item_id, S2)
    # Both are ready; the first runs, the other waits for its end.
    assert [item.state for item in await board.listed(session=S2, state="ready")] == ["ready"] * 2
    assert (board.turns(W), board.turns(R)) == (1, 0)
    await board.take(WRITER, first.item_id, S2)
    assert board.turns(R) == 0
    await board.finish(WRITER, first.item_id, S2, result="Drafted.")
    # The second is told, and its turn waits in line: the writer's turn still runs.
    assert [event.to for event in board.events("board.item_ready")] == [W, R]
    assert board.events("board.item_ready")[-1].data["in_line"] is True
    assert board.turns(R) == 0
    held = await board.store.item(second.item_id)
    assert held is not None and held.told
    # The writer ends its turn: the researcher's runs, never beside it.
    told = await board.store.item(first.item_id)
    assert told is not None
    await tools.team_reply(
        board.team, WRITER, ReplyIn(session=S2, request_id=told.told, text="My turn is over.")
    )
    assert board.turns(R) == 1
    # The result, then the answer, are turns of the shared record.
    turns = await board.world.store.turns_after(S2, 0, 10)
    assert [turn.text for turn in turns] == ["Drafted.", "My turn is over."]


# --- another account ------------------------------------------------------------------------------


async def test_a_member_of_another_account_never_sees_an_item_not_assigned_to_it(
    board: Board,
) -> None:
    secret = await board.add(title="The acquisition", text="Confidential.", labels=("m-and-a",))
    theirs = await board.add(title="Price the option", assignee="@analyst")
    # It lists the items assigned to it and no other: not their titles, labels or existence.
    assert [item.item_id for item in await board.listed(ANALYST)] == [theirs.item_id]
    assert await board.listed(ANALYST, assignee="@writer") == []
    assert await board.listed(ANALYST, label="m-and-a") == []
    # For it, the other item does not exist: the same sentence as for an id that is none.
    for call in (
        board.take(ANALYST, secret.item_id),
        board.update(ANALYST, secret.item_id),
        board.finish(ANALYST, secret.item_id),
        board.take(ANALYST, "nope"),
    ):
        why = await refused(call)
        assert (why.why, why.sentence) == ("no_item", boards.NO_ITEM)
    # It adds none to a board it does not read.
    assert (await refused(board.add(ANALYST))).why == "other_account"
    # It takes and finishes its own.
    assert (await board.take(ANALYST, theirs.item_id)).title == "Price the option"
    assert (await board.finish(ANALYST, theirs.item_id, result="Priced.")).state == "done"


# --- an item told and not taken -------------------------------------------------------------------


async def test_an_item_told_and_not_taken_in_time_is_released_and_its_creator_told_once(
    board: Board,
) -> None:
    item = await board.add(assignee="@writer", message_id="m1")
    held = await board.store.item(item.item_id)
    # Its assignee was told: it has the lease time to take it.
    assert held is not None and held.told
    assert held.take_by == board.world.clock.at + BOARD_LEASE_S
    assert not await boards.not_taken(board.team, item.item_id)
    board.world.clock.at += BOARD_LEASE_S
    assert await boards.not_taken(board.team, item.item_id)
    released = await board.store.item(item.item_id)
    assert released is not None
    assert (released.state, released.assignee, released.told, released.take_by) == (
        "ready",
        "",
        "",
        0.0,
    )
    assert released.note == boards.NOT_TAKEN_NOTE.format(name="@writer")
    # The person who added it is told, through their app, once: no agent is.
    (event,) = board.events("board.item_released")
    assert (event.to, event.person, event.by) == ("", "ann", "")
    assert event.data == {"item_id": item.item_id, "assignee": W}
    assert not await boards.not_taken(board.team, item.item_id)
    assert len(board.events("board.item_released")) == 1
    # It is ready for any member: another takes it, and the one that did not may too.
    assert (await board.take(RESEARCHER, item.item_id)).holder == R


async def test_an_agent_that_added_an_item_is_told_it_was_not_taken(board: Board) -> None:
    await board.working()
    item = await board.add(RESEARCHER, assignee="@writer")
    board.world.clock.at += BOARD_LEASE_S
    assert await boards.not_taken(board.team, item.item_id)
    (event,) = board.events("board.item_released")
    assert (event.to, event.person) == (R, "")


async def test_an_item_taken_assigned_again_or_ended_in_time_is_not_released(board: Board) -> None:
    taken = await board.add(assignee="@writer", title="Taken")
    moved = await board.add(assignee="@writer", title="Moved")
    ended = await board.add(assignee="@writer", title="Ended")
    nobody = await board.add(title="For anyone")
    await board.take(WRITER, taken.item_id)
    board.world.clock.at += BOARD_LEASE_S - 60
    # Assigned again: its new assignee has the whole time, from when it was told.
    await board.update(person(), moved.item_id, assignee="@researcher")
    await board.finish(person(), ended.item_id, outcome="cancelled")
    board.world.clock.at += 60
    for item in (taken, moved, ended, nobody):
        assert not await boards.not_taken(board.team, item.item_id), item.title
    assert board.events("board.item_released") == []
    held = await board.store.item(moved.item_id)
    assert held is not None and held.assignee == R
    assert held.take_by == board.world.clock.at - 60 + BOARD_LEASE_S
    # A lease that ended gives it back to its assignee, told again: the time starts again.
    board.world.clock.at += BOARD_LEASE_S
    assert await boards.lease_lapsed(board.team, taken.item_id)
    back = await board.store.item(taken.item_id)
    assert back is not None and back.take_by == board.world.clock.at + BOARD_LEASE_S


async def test_an_item_that_waits_for_an_agent_that_is_away_was_told_to_nobody(
    board: Board,
) -> None:
    caller = native()
    await tools.team_join(board.team, caller, JoinIn(session=S))
    item = await board.add(assignee="@claude-code")
    held = await board.store.item(item.item_id)
    assert held is not None and (held.told, held.take_by) == ("", 0.0)
    board.world.clock.at += 10 * BOARD_LEASE_S
    assert not await boards.not_taken(board.team, item.item_id)
    # Handed over at its next wait: its time to take it starts then.
    await tools.team_wait(board.team, caller, WaitIn(session=S, seconds=0))
    told = await board.store.item(item.item_id)
    assert told is not None and told.take_by == board.world.clock.at + BOARD_LEASE_S


async def test_in_session_mode_an_item_not_taken_hands_the_one_that_runs_after_it(
    board: Board,
) -> None:
    gather = await board.add(session=S2, title="Gather")
    first = await board.add(
        session=S2, title="Draft", assignee="@writer", blocked_by=(gather.item_id,)
    )
    await board.add(session=S2, title="Check", assignee="@researcher", blocked_by=(gather.item_id,))
    await board.take(agent(OWN, "Assistant"), gather.item_id, S2)
    await board.finish(agent(OWN, "Assistant"), gather.item_id, S2)
    assert [event.to for event in board.events("board.item_ready")] == [W]
    board.world.clock.at += BOARD_LEASE_S
    assert await boards.not_taken(board.team, first.item_id)
    assert [event.to for event in board.events("board.item_ready")] == [W, R]


# --- what a wait reads of the board ---------------------------------------------------------------


async def test_a_wait_of_a_member_that_was_present_never_reads_the_board(board: Board) -> None:
    caller = native()
    await tools.team_join(board.team, caller, JoinIn(session=S))
    counted = Counted(board.store)
    team = dataclasses.replace(board.team, board=counted)

    async def wait() -> object:
        return (await tools.team_wait(team, caller, WaitIn(session=S, seconds=0))).message

    # Its first wait here: it was away, so the items that waited are read, in one bounded read.
    assert await wait() is None and counted.calls == ["list"]
    for _ in range(5):
        board.world.clock.at += 20
        assert await wait() is None
    assert counted.calls == ["list"]
    # Present: an item assigned to it is handed as a message is, and no wait reads the board.
    item = await board.add(assignee="@claude-code")
    counted.calls.clear()
    handed = await wait()
    assert handed is not None and item.item_id in handed.text  # type: ignore[attr-defined]
    assert counted.calls == []


# --- what an assignee was told stands, and a turn that has not started does not outlive it --------


async def test_assigning_an_item_to_its_assignee_keeps_what_it_was_told_and_its_time(
    board: Board,
) -> None:
    item = await board.add(assignee="@writer")
    told = await board.store.item(item.item_id)
    assert told is not None and told.told and told.take_by
    board.world.clock.at += 60
    out = await board.update(person("bob"), item.item_id, assignee="@writer")
    assert out.assignee == W
    held = await board.store.item(item.item_id)
    # Nothing changed for the writer: it is not told again, and its time to take it stands.
    assert held is not None and (held.told, held.take_by) == (told.told, told.take_by)
    assert [event.to for event in board.events("board.item_ready")] == [W]
    board.world.clock.at = told.take_by
    assert await boards.not_taken(board.team, item.item_id)
    assert len(board.events("board.item_released")) == 1


async def test_a_turn_in_line_for_an_item_released_meanwhile_never_starts(board: Board) -> None:
    running = await board.working("@researcher", "m1", S2)
    item = await board.add(session=S2, assignee="@writer")
    held = await board.store.item(item.item_id)
    assert held is not None
    turn = await board.world.store.request(held.told)
    assert turn is not None and turn.in_line
    # Not taken in time: the item is anyone's, and the turn that told the writer is refused.
    board.world.clock.at += BOARD_LEASE_S
    assert await boards.not_taken(board.team, item.item_id)
    refused_one = await board.world.store.request(held.told)
    assert refused_one is not None
    assert (refused_one.state, refused_one.refusal) == ("refused", boards.NO_LONGER_ASSIGNED)
    # The researcher takes it and ends it; its answer hands the place on: nothing starts the writer.
    await board.take(RESEARCHER, item.item_id, S2)
    await board.finish(RESEARCHER, item.item_id, S2, result="Done.")
    await tools.team_reply(
        board.team, RESEARCHER, ReplyIn(session=S2, request_id=running, text="Mine.")
    )
    assert board.turns(W) == 0 and board.turns(R) == 1


async def test_a_turn_in_line_for_an_item_assigned_to_another_never_starts(board: Board) -> None:
    running = await board.working("@researcher", "m1", S2)
    item = await board.add(session=S2, assignee="@writer")
    held = await board.store.item(item.item_id)
    assert held is not None
    await board.update(person("bob"), item.item_id, S2, assignee="@assistant")
    first = await board.world.store.request(held.told)
    assert first is not None and first.state == "refused"
    await tools.team_reply(
        board.team, RESEARCHER, ReplyIn(session=S2, request_id=running, text="Mine.")
    )
    # The assistant has the item: its turn runs, and nothing starts the writer.
    assert [uid for _, uid in board.world.deliverer.delivered] == [R, OWN]


async def test_an_item_cancelled_before_a_native_agent_was_handed_it_is_not_handed(
    board: Board,
) -> None:
    caller = native()
    await tools.team_join(board.team, caller, JoinIn(session=S))
    await tools.team_wait(board.team, caller, WaitIn(session=S, seconds=0))
    await board.working("@claude-code", "m1")
    out = await tools.team_wait(board.team, caller, WaitIn(session=S, seconds=0))
    assert out.message is not None
    # It works on a message: the item it is assigned waits behind it, then is cancelled.
    item = await board.add(assignee="@claude-code")
    held = await board.store.item(item.item_id)
    assert held is not None and held.told
    await board.finish(person(), item.item_id, outcome="cancelled")
    await tools.team_reply(
        board.team, caller, ReplyIn(session=S, request_id=out.message.request_id, text="Mine.")
    )
    after = await tools.team_wait(board.team, caller, WaitIn(session=S, seconds=0))
    assert after.message is None


async def test_an_item_its_holder_ends_reads_no_turn(board: Board) -> None:
    item = await board.add(assignee="@writer")
    await board.take(WRITER, item.item_id)
    counted = Counted(board.world.store)
    team = dataclasses.replace(board.team, store=counted)
    await boards.team_board_finish(
        team, WRITER, BoardFinishIn(session=S, item_id=item.item_id, result="Done.")
    )
    # Taken by the member it was told to: nothing is read of the turn that told it.
    assert "request" not in counted.calls and "mark" not in counted.calls
