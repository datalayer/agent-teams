# Copyright (c) 2025-2026 Datalayer, Inc.
#
# BSD 3-Clause License

"""Session mode: who holds a shared session's place while turns end and messages come.

Two things hold whatever is interleaved: exactly one turn holds the place
from its start until its answer is recorded and the place is handed on,
and the members named in one message answer before the line moves.

Nothing sleeps: a test stops a task at a step it names (`Gated`), or lets
another task run before and after every call of the store (`Stepped`), and
shifts when each task starts to walk through the interleavings.
"""

from __future__ import annotations

import asyncio
import dataclasses
from typing import Any, Awaitable, Dict, Generator, List, Tuple

import pytest

from agent_teams.mentions import tools
from agent_teams.mentions.contract import MENTION_DEADLINE_S, turn_key
from agent_teams.mentions.store import Member, Request
from agent_teams.mentions.tools import HANDOVER_S, NOT_YOUR_TURN, ReplyIn, WaitIn

from .test_teams_tools import (  # noqa: F401
    OWN,
    S2,
    Counted,
    Deliverer,
    N,
    R,
    S,
    W,
    World,
    _answer,
    _joined,
    _started,
    agent,
    person,
    refused,
    world,
)


class _Yield:
    """One step given to the other tasks: no time passes."""

    def __await__(self) -> Generator[None, None, None]:
        yield


class Gated(Deliverer):
    """A deliverer that stops at a step a test names, until the test lets it go.

    It also checks, each time a turn of the shared session is started, that
    the turn holds the session's place, that every turn started before it
    ended, and that every answer given so far is in the history.
    """

    def __init__(self, world: World) -> None:  # noqa: F811
        super().__init__()
        self.world = world
        self.gates: Dict[str, asyncio.Event] = {}
        self.reached: Dict[str, asyncio.Event] = {}
        self.turns: List[str] = []

    def hold(self, step: str) -> None:
        self.gates[step] = asyncio.Event()
        self.reached[step] = asyncio.Event()

    def let_go(self, step: str) -> None:
        self.gates.pop(step).set()

    async def _pass(self, step: str) -> None:
        gate = self.gates.get(step)
        if gate is not None:
            self.reached[step].set()
            await gate.wait()

    def _one_turn(self, request: Request) -> None:
        store = self.world.store
        assert store._turn.get(S2) == request.id, "a turn started that does not hold the place"
        before = [store._requests[started] for started in self.turns]
        assert all(turn.state in ("answered", "refused") for turn in before), (
            "a turn started beside a running one"
        )
        answered = sum(1 for turn in before if turn.state == "answered")
        history = store._histories[S2].turns
        recorded = sum(1 for turn in history if turn.author.get("kind") == "agent")
        assert recorded == answered, "a turn started before the answer before it was recorded"
        self.turns.append(request.id)

    async def deliver(self, request: Request, member: Member) -> None:
        await self._pass(f"start:{member.agent_uid}")
        if request.session == S2 and member.agent_uid not in self.fails:
            self._one_turn(request)
        await super().deliver(request, member)

    async def post(self, address: str, author: Dict[str, Any], text: str, **how: Any) -> None:
        await self._pass("post")
        await super().post(address, author, text, **how)


class Stepped:
    """A store that lets the other tasks run before and after each of its calls.

    What a store over a network is: every call is a place where another
    call may come first. The calls are counted, with what they were given.
    """

    def __init__(self, inner: Any) -> None:
        self.inner = inner
        self.calls: List[Tuple[str, Dict[str, Any]]] = []

    def __getattr__(self, name: str) -> Any:
        found = getattr(self.inner, name)
        if not asyncio.iscoroutinefunction(found):
            return found

        async def stepped(*given: Any, **named: Any) -> Any:
            await _Yield()
            self.calls.append((name, named))
            answered = await found(*given, **named)
            await _Yield()
            return answered

        return stepped


def gated(world: World) -> Gated:  # noqa: F811
    deliverer = Gated(world)
    world.deliverer = deliverer  # type: ignore[assignment]
    world.team = dataclasses.replace(world.team, deliverer=deliverer)
    return deliverer


async def later(steps: int, work: Awaitable[Any]) -> Any:
    for _ in range(steps):
        await _Yield()
    return await work


async def _in_line(world: World, message: str, uid: str) -> bool:  # noqa: F811
    held = await world.store.request(turn_key(S2, message, uid))
    assert held is not None
    return held.in_line


# --- the place is held until the answer is recorded and handed on -------------------------------


async def test_a_message_that_comes_while_an_answer_is_recorded_waits_in_line(
    world: World,  # noqa: F811
) -> None:
    deliverer = gated(world)
    await tools.person_said(world.team, person(), S2, "@writer go", "m1")
    deliverer.hold("post")
    reply = asyncio.create_task(_answer(world, W, "m1"))
    await deliverer.reached["post"].wait()
    # The answer is written, and neither shown nor handed on yet: the writer's turn
    # still holds the place.
    answered = await world.store.request(turn_key(S2, "m1", W))
    assert answered is not None and answered.state == "answered"
    said = await tools.person_said(world.team, person("bob"), S2, "@researcher check", "m2")
    assert [request.state for request in said.requests] == ["delivered"]
    assert await _in_line(world, "m2", R) and _started(world) == [W]
    # The handover gives it the place, once the answer is shown and in the history.
    deliverer.let_go("post")
    await reply
    assert _started(world) == [W, R]
    turns = await world.store.turns_after(S2, 0, 10)
    assert [turn.text for turn in turns] == ["@writer go", "Mine.", "@researcher check"]


async def test_the_member_named_next_runs_before_a_message_that_came_while_the_answer_was_recorded(
    world: World,  # noqa: F811
) -> None:
    deliverer = gated(world)
    await tools.person_said(world.team, person(), S2, "@writer then @researcher", "m1")
    deliverer.hold("post")
    reply = asyncio.create_task(_answer(world, W, "m1"))
    await deliverer.reached["post"].wait()
    said = await tools.person_said(world.team, person("bob"), S2, "@assistant and you", "m2")
    assert [request.state for request in said.requests] == ["delivered"]
    assert _started(world) == [W]
    deliverer.let_go("post")
    await reply
    # The researcher answers the same message: before the message that came later.
    assert _started(world) == [W, R]
    assert await _in_line(world, "m2", OWN)
    await _answer(world, R, "m1")
    assert _started(world) == [W, R, OWN]


@pytest.mark.parametrize("second", range(24))
async def test_whatever_is_interleaved_one_turn_holds_the_place_and_the_named_order_is_finished(
    world: World,  # noqa: F811
    second: int,
) -> None:
    deliverer = gated(world)
    store = Stepped(world.store)
    team = world.team = dataclasses.replace(world.team, store=store)
    await tools.person_said(team, person(), S2, "@writer then @researcher", "m1")
    for third in range(24):
        # The same three calls, each started a few steps later than in the round before:
        # the answer of the turn that runs, and two messages of two other people.
        round_ = f"{second}-{third}"
        # A minute on: a person's limit of messages a minute is not what is tested here.
        world.clock.at += 61
        first, m2, m3 = f"m1-{round_}", f"m2-{round_}", f"m3-{round_}"
        if third:
            await tools.person_said(team, person(), S2, "@writer then @researcher", first)
        else:
            first = "m1"
        await asyncio.gather(
            _answer(world, W, first),
            later(second, tools.person_said(team, person("bob"), S2, "@assistant go", m2)),
            later(third, tools.person_said(team, person("cy"), S2, "@writer more", m3)),
        )
        # The researcher was named in the message the writer answered: it runs next,
        # whenever the two other messages came.
        assert _started(world)[-2:] == [W, R], round_
        assert await _in_line(world, m2, OWN) and await _in_line(world, m3, W), round_
        await _answer(world, R, first)
        # Then the two that came meanwhile, in the order they were claimed.
        claimed = sorted(
            (turn_key(S2, m2, OWN), turn_key(S2, m3, W)),
            key=lambda request_id: world.store._requests[request_id].seq,
        )
        for request_id in claimed:
            assert deliverer.turns[-1] == request_id, round_
            held = world.store._requests[request_id]
            await _answer(world, held.to, held.message_id)
        assert world.store._turn.get(S2) is None and not world.store._line.get(S2), round_
    # Every turn started once, and each was checked where it started (`Gated._one_turn`).
    assert len(deliverer.turns) == len(set(deliverer.turns)) == 4 * 24


async def test_a_place_nobody_handed_on_is_kept_for_the_handover_then_taken_up(
    world: World,  # noqa: F811
) -> None:
    await tools.person_said(world.team, person(), S2, "@writer then @researcher", "m1")
    await tools.person_said(world.team, person("bob"), S2, "@assistant check", "m2")
    # The writer's turn ends with nothing run after it: a server that stopped between the two.
    await world.store.mark(
        turn_key(S2, "m1", W),
        state="answered",
        answer="Mine.",
        deadline=world.clock.at + HANDOVER_S,
    )
    said = await tools.person_said(world.team, person("cy"), S2, "@writer and you", "m3")
    # The place is the writer's turn's for its handover: nothing runs in its stead.
    assert [request.state for request in said.requests] == ["delivered"]
    assert _started(world) == [W]
    # Past it, the next message that comes takes the handover up: the member named after
    # the writer first, then the line in its order.
    world.clock.at += HANDOVER_S
    await tools.person_said(world.team, person("dee"), S2, "@assistant last", "m4")
    assert _started(world) == [W, R]
    await _answer(world, R, "m1")
    await _answer(world, OWN, "m2")
    await _answer(world, W, "m3")
    assert _started(world) == [W, R, OWN, W, OWN]


async def test_a_turn_past_its_time_that_nobody_closed_gives_its_place_to_who_it_named(
    world: World,  # noqa: F811
) -> None:
    await tools.person_said(world.team, person(), S2, "@writer then @researcher", "m1")
    world.clock.at += MENTION_DEADLINE_S
    # No deadline was told: a message that comes finds the place held past its time.
    said = await tools.person_said(world.team, person("bob"), S2, "@assistant check", "m2")
    assert [request.state for request in said.requests] == ["delivered"]
    assert world.deliverer.refusals == [(S2, person().key, "@writer did not answer in time.")]
    # The researcher was named after the writer: it runs before the message that found it.
    assert _started(world) == [W, R]
    await _answer(world, R, "m1")
    assert _started(world) == [W, R, OWN]


# --- a message in line is answered by nobody ----------------------------------------------------


async def test_a_member_never_answers_a_message_that_waits_in_line(world: World) -> None:  # noqa: F811
    await tools.person_said(world.team, person(), S2, "@writer go", "m1")
    await tools.person_said(world.team, person("bob"), S2, "@researcher then @assistant", "m2")
    request_id = turn_key(S2, "m2", R)
    # Its member is told of it, with its id: it answers nothing of it before its turn.
    for progress in (False, True):
        said = ReplyIn(session=S2, request_id=request_id, text="Early.", progress=progress)
        no = await refused(tools.team_reply(world.team, agent(R), said))
        assert (no.why, no.sentence) == ("in_line", NOT_YOUR_TURN)
    held = await world.store.request(request_id)
    assert held is not None and held.in_line and (held.state, held.progress) == ("read", 0)
    assert world.deliverer.posts == [] and _started(world) == [W]
    assert [turn.text for turn in await world.store.turns_after(S2, 0, 10)] == [
        "@writer go",
        "@researcher then @assistant",
    ]
    # In its turn it answers, and the member named after it runs.
    await _answer(world, W, "m1")
    await _answer(world, R, "m2", "In my turn.")
    assert _started(world) == [W, R, OWN]


async def test_a_native_agent_spends_no_post_on_a_message_that_waits_in_line(
    world: World,  # noqa: F811
) -> None:
    caller = await _joined(world, S2)
    await tools.team_wait(world.team, caller, WaitIn(session=S2, seconds=0))
    await tools.person_said(world.team, person(), S2, "@writer go", "m1")
    await tools.person_said(world.team, person("bob"), S2, "@claude-code look", "m2")
    request_id = turn_key(S2, "m2", N)
    no = await refused(
        tools.team_reply(
            world.team, caller, ReplyIn(session=S2, request_id=request_id, text="Early.")
        )
    )
    assert no.why == "in_line"
    await _answer(world, W, "m1")
    handed = await tools.team_wait(world.team, caller, WaitIn(session=S2, seconds=0))
    assert handed.message is not None and handed.message.request_id == request_id
    # Its one answer is still its own.
    await tools.team_reply(
        world.team, caller, ReplyIn(session=S2, request_id=request_id, text="In my turn.")
    )
    assert [post["text"] for post in world.deliverer.posts] == ["Mine.", "In my turn."]


# --- the members named in one message answer before the line moves ------------------------------


async def test_a_member_named_next_that_cannot_be_started_is_passed_over_before_the_line(
    world: World,  # noqa: F811
) -> None:
    await tools.person_said(
        world.team, person(), S2, "@writer then @researcher then @assistant", "m1"
    )
    await tools.person_said(world.team, person("bob"), S2, "@writer again", "m2")
    world.deliverer.fails.add(R)
    await _answer(world, W, "m1")
    # The researcher's runtime did not start: the assistant, named in the same message,
    # runs before the message that came later.
    assert _started(world) == [W, OWN]
    assert await _in_line(world, "m2", W)
    assert [reader for _, reader, _ in world.deliverer.refusals] == [person().key]
    refused_one = await world.store.request(turn_key(S2, "m1", R))
    assert refused_one is not None and refused_one.state == "refused"
    await _answer(world, OWN, "m1")
    assert _started(world) == [W, OWN, W]


async def test_the_first_member_named_that_cannot_be_started_gives_its_place_to_the_next_named(
    world: World,  # noqa: F811
) -> None:
    deliverer = gated(world)
    deliverer.fails.add(R)
    deliverer.hold(f"start:{R}")
    first = asyncio.create_task(
        tools.person_said(world.team, person(), S2, "@researcher then @writer", "m1")
    )
    await deliverer.reached[f"start:{R}"].wait()
    # A message comes while the researcher is being started: it waits in line.
    await tools.person_said(world.team, person("bob"), S2, "@assistant and you", "m2")
    deliverer.let_go(f"start:{R}")
    said = await first
    # The writer was named in the same message: it has the place, and the person is told
    # both what was refused and what runs.
    assert _started(world) == [W]
    assert [request.request_id for request in said.requests] == [turn_key(S2, "m1", W)]
    assert len(said.refusals) == 1 and "@researcher was not run" in said.refusals[0]
    await _answer(world, W, "m1")
    assert _started(world) == [W, OWN]


async def test_a_turn_in_line_whose_member_cannot_answer_gives_its_place_to_who_it_named(
    world: World,  # noqa: F811
) -> None:
    await tools.person_said(world.team, person(), S2, "@writer go", "m1")
    await tools.person_said(world.team, person("bob"), S2, "@researcher then @assistant", "m2")
    await tools.person_said(world.team, person("cy"), S2, "@writer again", "m3")
    held = await world.store.member(S2, R, None)
    assert held is not None
    world.store.add_member(S2, held.model_copy(update={"running": False}))
    await _answer(world, W, "m1")
    # The researcher is not running when its turn comes: the assistant, named after it in
    # the same message, runs before the message behind it.
    assert world.deliverer.refusals == [
        (S2, person("bob").key, "@researcher is not running: it was not run.")
    ]
    assert _started(world) == [W, OWN]
    assert await _in_line(world, "m3", W)
    await _answer(world, OWN, "m2")
    assert _started(world) == [W, OWN, W]


async def test_a_turn_in_line_that_cannot_be_started_gives_its_place_to_who_it_named(
    world: World,  # noqa: F811
) -> None:
    await tools.person_said(world.team, person(), S2, "@writer go", "m1")
    await tools.person_said(world.team, person("bob"), S2, "@researcher then @assistant", "m2")
    await tools.person_said(world.team, person("cy"), S2, "@writer again", "m3")
    world.deliverer.fails.add(R)
    await _answer(world, W, "m1")
    assert _started(world) == [W, OWN]
    assert await _in_line(world, "m3", W)


# --- what a handover costs ----------------------------------------------------------------------


async def test_a_handover_is_one_step_of_the_store_and_a_turn_in_line_is_its_claim(
    world: World,  # noqa: F811
) -> None:
    store = Counted(world.store)
    team = dataclasses.replace(world.team, store=store)
    await tools.person_said(team, person(), S2, "@writer then @researcher", "m1")
    store.calls.clear()
    # A message that comes while a turn runs: one claim puts it in line, nothing asks for
    # the line.
    await tools.person_said(team, person("bob"), S2, "@assistant and you", "m2")
    assert sorted(store.calls) == ["append_turn", "claim", "log_event", "members", "session"]
    store.calls.clear()
    # The answer of a turn with a member named after it: the handover is that member's
    # claim (and its read), and nothing asks for the line.
    await tools.team_reply(
        team, agent(W), ReplyIn(session=S2, request_id=turn_key(S2, "m1", W), text="Mine.")
    )
    assert sorted(store.calls) == [
        "append_turn",
        "claim",
        "log_event",
        "mark",
        "member",
        "request",
        "session",
    ]
    store.calls.clear()
    # The answer of the last member named: one ask gives the place to the first in line
    # (and reads its member, to start it).
    await tools.team_reply(
        team, agent(R), ReplyIn(session=S2, request_id=turn_key(S2, "m1", R), text="Mine.")
    )
    assert sorted(store.calls) == [
        "append_turn",
        "mark",
        "member",
        "request",
        "session",
        "turn_after",
    ]
    assert _started(world) == [W, R, OWN]


async def test_team_mode_writes_no_line_and_reads_nothing_more(world: World) -> None:  # noqa: F811
    store = Stepped(world.store)
    team = dataclasses.replace(world.team, store=store)
    await asyncio.gather(
        tools.person_said(team, person(), S, "@writer go", "m1"),
        tools.person_said(team, person("bob"), S, "@researcher go", "m2"),
    )
    assert sorted(_started(world)) == sorted([W, R])
    await tools.team_reply(
        team, agent(W), ReplyIn(session=S, request_id=turn_key(S, "m1", W), text="Mine.")
    )
    names = [name for name, _ in store.calls]
    assert sorted(names) == sorted(
        ["session", "members", "claim", "log_event"] * 2 + ["request", "mark", "session"]
    )
    # A claim of team mode names no place and no turn to take it from.
    claims = [named for name, named in store.calls if name == "claim"]
    assert [(named["place"], named["after"]) for named in claims] == [("", ""), ("", "")]
    assert world.store._turn == {} and world.store._line == {}


# --- a deadline closed by its timer and by the message that finds it ------------------------------


@pytest.mark.parametrize("late", range(12))
async def test_a_deadline_closed_by_its_timer_and_by_a_message_at_once_is_told_once(
    world: World,  # noqa: F811
    late: int,
) -> None:
    await tools.person_said(world.team, person(), S2, "@writer go", "m1")
    world.clock.at += MENTION_DEADLINE_S + 1
    team = dataclasses.replace(world.team, store=Stepped(world.store))

    async def timer() -> None:
        # The timer comes ``late`` steps after the message.
        for _ in range(late):
            await _Yield()
        await tools.overdue(team, turn_key(S2, "m1", W))

    await asyncio.gather(
        timer(), tools.person_said(team, person("bob"), S2, "@researcher check", "m2")
    )
    # Whichever closes it, its sender is told once and what follows it runs once.
    assert world.deliverer.refusals == [(S2, person().key, "@writer did not answer in time.")]
    assert _started(world) == [W, R]
