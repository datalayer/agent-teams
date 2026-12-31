# Copyright (c) 2025-2026 Datalayer, Inc.
#
# BSD 3-Clause License

"""Following a session without missing anything, and a turn's time.

Each "never" of the design has its test here: a member is never told of its
own messages, answers or status; a gap is never hidden; a progress post
never wakes anybody; a turn's time never runs while it waits for a person.
"""

from __future__ import annotations

import asyncio

from agent_teams.mentions import tools
from agent_teams.mentions.contract import (
    ATTACHED_PROGRESS_POSTS,
    EVENT_LOG_ROWS,
    EVENT_POLL_S,
    EVENT_TYPES,
    MENTION_DEADLINE_S,
    READ_ROWS,
    TURN_ENDING_S,
)
from agent_teams.mentions.safeguards import PROGRESS_SPENT
from agent_teams.mentions.store import MemoryStore, TeamEvent, task_state, told
from agent_teams.mentions.tools import AskIn, ReplyIn, StatusIn

from .test_teams_tools import OWN, R, S, W, World, agent, person, refused, world  # noqa: F401


def _event(n: int, **how: str) -> TeamEvent:
    return TeamEvent(type="team.message", session=S, id=f"e{n}", **how)


async def _asked(world: World, to: str = "@researcher", message: str = "m1") -> str:  # noqa: F811
    said = await tools.person_said(world.team, person(), S, f"{to} go", message)
    return said.requests[0].request_id


# --- the cursor, the gap, the same id -----------------------------------------------------------


async def test_every_event_carries_a_cursor_and_a_member_resumes_from_it(world: World) -> None:  # noqa: F811
    first = await _asked(world, "@researcher", "m1")
    await _asked(world, "@writer", "m2")
    second = await _asked(world, "@researcher", "m3")
    read = await tools.follow(world.team, agent(R), S)
    assert [event.data["request_id"] for event in read.events] == [first, second]
    assert [event.cursor for event in read.events] == [1, 3]
    assert (read.cursor, read.truncated, read.poll_after_s) == (3, False, EVENT_POLL_S)
    # It saved the cursor of the first: after a restart it is told the second, once.
    again = await tools.follow(world.team, agent(R), S, after=1)
    assert [event.data["request_id"] for event in again.events] == [second]
    assert (await tools.follow(world.team, agent(R), S, after=again.cursor)).events == []
    # What was published is what was logged: each with its cursor.
    assert [event.cursor for event in world.deliverer.events] == [1, 2, 3]
    assert all(event.type in EVENT_TYPES for event in world.deliverer.events)


async def test_a_gap_is_said_truncated_never_hidden() -> None:
    store = MemoryStore()
    for n in range(EVENT_LOG_ROWS + 5):
        await store.log_event(_event(n, to=R))
    # Five events fell out of the log: a member whose cursor is before them is told so.
    read = await store.events_after(S, R, 2, READ_ROWS)
    assert read.truncated and read.events[0].cursor == 6 and len(read.events) == READ_ROWS
    assert read.cursor == read.events[-1].cursor
    # A cursor at the edge of what is kept misses nothing.
    assert not (await store.events_after(S, R, 5, READ_ROWS)).truncated
    assert not (await store.events_after(S, R, EVENT_LOG_ROWS + 5, READ_ROWS)).truncated
    # A new member of a session whose log is short misses nothing either.
    fresh = MemoryStore()
    await fresh.log_event(_event(0, to=R))
    assert not (await fresh.events_after(S, R, 0, READ_ROWS)).truncated
    assert (await fresh.events_after("OTHER", R, 0, READ_ROWS)) == ([], 0, False)


async def test_the_same_event_keeps_its_id_and_its_cursor() -> None:
    store = MemoryStore()
    once = await store.log_event(_event(1, to=R))
    twice = await store.log_event(_event(1, to=R))
    assert once == twice and once.cursor == 1
    assert len((await store.events_after(S, R, 0, READ_ROWS)).events) == 1


async def test_a_message_claimed_twice_is_told_under_one_id(world: World) -> None:  # noqa: F811
    await _asked(world)
    await _asked(world)
    ids = [event.id for event in world.deliverer.events]
    assert len(ids) == 1 or len(set(ids)) == 1


# --- never its own ------------------------------------------------------------------------------


def test_a_member_is_never_told_of_its_own_acts_or_of_another_s_events() -> None:
    mine = _event(1, by=R)
    assert not told(mine, R) and told(mine, W)
    for_writer = _event(2, to=W)
    assert told(for_writer, W) and not told(for_writer, R)
    # An event for a person is shown by an app: no agent is told.
    assert not told(_event(3, person="ann"), R)
    # Addressed to itself by its own act: still not told.
    assert not told(_event(4, to=R, by=R), R)


async def test_a_member_is_never_told_of_its_own_message(world: World) -> None:  # noqa: F811
    await _asked(world)
    asking = asyncio.ensure_future(
        tools.team_ask(world.team, agent(R), AskIn(session=S, to="@writer", text="Draft it."))
    )
    for _ in range(20):
        await asyncio.sleep(0)
    sent = world.deliverer.events[-1]
    assert (sent.to, sent.by) == (W, R)
    assert [e.id for e in (await tools.follow(world.team, agent(W, "Writer"), S)).events] == [
        sent.id
    ]
    # The researcher is told of the message it was sent, never of the one it sent.
    mine = (await tools.follow(world.team, agent(R), S)).events
    assert sent.id not in [event.id for event in mine] and len(mine) == 1
    asking.cancel()


async def test_a_member_is_never_told_of_its_own_answer_and_the_asker_is(world: World) -> None:  # noqa: F811
    await _asked(world)
    asking = asyncio.ensure_future(
        tools.team_ask(world.team, agent(R), AskIn(session=S, to="@writer", text="Draft it."))
    )
    for _ in range(20):
        await asyncio.sleep(0)
    request_id = world.deliverer.events[-1].data["request_id"]
    await tools.team_reply(
        world.team, agent(W, "Writer"), ReplyIn(session=S, request_id=request_id, text="Done.")
    )
    await asking
    answer = world.deliverer.events[-1]
    assert (answer.id, answer.to, answer.by) == (f"answer:{request_id}", R, W)
    assert answer.data == {"request_id": request_id, "state": "answered"}
    writer = (await tools.follow(world.team, agent(W, "Writer"), S)).events
    assert answer.id not in [event.id for event in writer]
    assert answer.id in [e.id for e in (await tools.follow(world.team, agent(R), S)).events]


async def test_an_answer_to_a_person_tells_no_agent(world: World) -> None:  # noqa: F811
    request_id = await _asked(world)
    before = len(world.deliverer.events)
    await tools.team_reply(
        world.team, agent(R), ReplyIn(session=S, request_id=request_id, text="Here.")
    )
    assert len(world.deliverer.events) == before


async def test_a_member_is_never_told_of_its_own_status(world: World) -> None:  # noqa: F811
    await tools.team_status(world.team, agent(R), StatusIn(session=S, status="working"))
    status = world.deliverer.events[-1]
    assert status.by == R and not told(status, R) and told(status, W)
    assert (await tools.follow(world.team, agent(R), S)).events == []


async def test_following_asks_the_scope_and_the_membership(world: World) -> None:  # noqa: F811
    why = await refused(tools.follow(world.team, agent(R, scopes=frozenset()), S))
    assert why.why == "scope"
    why = await refused(tools.follow(world.team, agent(R, member=False), S))
    assert why.why == "not_a_member"


# --- a progress post ----------------------------------------------------------------------------


async def test_a_progress_post_never_wakes_anybody_and_renews_the_turn(world: World) -> None:  # noqa: F811
    request_id = await _asked(world)
    before = list(world.deliverer.events)
    world.clock.at += 400
    out = await tools.team_reply(
        world.team,
        agent(R),
        ReplyIn(session=S, request_id=request_id, text="Half way.", progress=True),
    )
    # It is shown, and it is no event: nobody is told, nothing is delivered.
    assert world.deliverer.events == before
    assert world.deliverer.posts[-1]["progress"] is True
    assert len(world.deliverer.delivered) == 1
    # The ten minutes run again from the post.
    assert out.answer_within_s == MENTION_DEADLINE_S and not out.late
    held = await world.store.request(request_id)
    assert held is not None and held.deadline == world.clock.at + MENTION_DEADLINE_S
    assert held.progress == 1 and held.state == "read"


async def test_every_agent_has_three_progress_posts_a_message(world: World) -> None:  # noqa: F811
    request_id = await _asked(world)
    reply = {"session": S, "request_id": request_id, "progress": True}
    for n in range(ATTACHED_PROGRESS_POSTS):
        await tools.team_reply(world.team, agent(R), ReplyIn(text=f"step {n}", **reply))
    why = await refused(tools.team_reply(world.team, agent(R), ReplyIn(text="more", **reply)))
    assert (why.why, why.sentence) == ("posts", PROGRESS_SPENT.format(most=3))
    # The answer is still its to post.
    await tools.team_reply(
        world.team, agent(R), ReplyIn(session=S, request_id=request_id, text="The answer.")
    )


# --- a turn's time ------------------------------------------------------------------------------


async def test_overdue_follows_the_renewed_deadline(world: World) -> None:  # noqa: F811
    request_id = await _asked(world)
    world.clock.at += 500
    await tools.team_reply(
        world.team, agent(R), ReplyIn(session=S, request_id=request_id, text="…", progress=True)
    )
    # The first deadline passes: the post renewed it, so nobody is told the agent is late.
    world.clock.at += 200
    await tools.overdue(world.team, request_id)
    assert world.deliverer.refusals == []
    world.clock.at += MENTION_DEADLINE_S
    await tools.overdue(world.team, request_id)
    assert len(world.deliverer.refusals) == 1
    late = await tools.team_reply(
        world.team, agent(R), ReplyIn(session=S, request_id=request_id, text="Late.")
    )
    assert late.late


async def test_a_turn_s_time_never_runs_while_it_waits_for_a_person(world: World) -> None:  # noqa: F811
    request_id = await _asked(world)
    world.clock.at += 100
    waiting = await tools.waiting(world.team, request_id, "ann")
    assert waiting is not None and task_state(waiting) == "input_required"
    assert waiting.left == MENTION_DEADLINE_S - 100
    # A day passes on the approval: the turn is not overdue, not ending, and not late.
    world.clock.at += 86_400
    await tools.overdue(world.team, request_id)
    assert world.deliverer.refusals == []
    assert not await tools.turn_ending(world.team, request_id)
    assert (await world.store.open_request(S, R)) is not None
    resumed = await tools.resumed(world.team, request_id)
    assert resumed is not None and task_state(resumed) == "working"
    # It has what it had left when it stopped.
    assert resumed.deadline == world.clock.at + MENTION_DEADLINE_S - 100
    out = await tools.team_reply(
        world.team, agent(R), ReplyIn(session=S, request_id=request_id, text="Approved, done.")
    )
    assert not out.late
    # Nothing waits or resumes once it is answered.
    assert await tools.waiting(world.team, request_id, "ann") is None
    assert await tools.resumed(world.team, request_id) is None


async def test_a_member_is_told_once_when_a_sixth_of_its_turn_is_left(world: World) -> None:  # noqa: F811
    assert TURN_ENDING_S * 6 == MENTION_DEADLINE_S
    request_id = await _asked(world)
    world.clock.at += MENTION_DEADLINE_S - TURN_ENDING_S - 1
    assert not await tools.turn_ending(world.team, request_id)
    world.clock.at += 1
    assert await tools.turn_ending(world.team, request_id)
    ending = world.deliverer.events[-1]
    assert (ending.type, ending.to) == ("team.turn_ending", R)
    assert ending.data == {"request_id": request_id, "left_s": TURN_ENDING_S}
    # Once per deadline.
    assert not await tools.turn_ending(world.team, request_id)
    # A progress post renews the deadline: it is told again before the new one.
    await tools.team_reply(
        world.team, agent(R), ReplyIn(session=S, request_id=request_id, text="…", progress=True)
    )
    assert not await tools.turn_ending(world.team, request_id)
    world.clock.at += MENTION_DEADLINE_S - 10
    assert await tools.turn_ending(world.team, request_id)
    assert world.deliverer.events[-1].id != ending.id
    # Never after the answer, and never past the deadline.
    await tools.team_reply(
        world.team, agent(R), ReplyIn(session=S, request_id=request_id, text="Done.")
    )
    assert not await tools.turn_ending(world.team, request_id)
    other = await _asked(world, "@writer", "m2")
    world.clock.at += MENTION_DEADLINE_S + 1
    assert not await tools.turn_ending(world.team, other)
    assert OWN
