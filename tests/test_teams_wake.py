# Copyright (c) 2025-2026 Datalayer, Inc.
#
# BSD 3-Clause License

"""Wake-ups: what a member may ask, whose it is, and what a wake-up never does.

Each "never" has its test: a wake-up never fires once per missed
occurrence, never asks another agent, never outlives the person it runs
for, never runs more often than the bound, and never wakes a native agent
that is away, never runs beside a running turn of a shared session, and
never starts an agent that is not running.
"""

from __future__ import annotations

import dataclasses
from datetime import datetime, timezone
from typing import Set

import pytest

from agent_teams.mentions import chain as chains
from agent_teams.mentions import tools, wake
from agent_teams.mentions.contract import (
    ATTACHED_PRESENT_S,
    MENTION_DEADLINE_S,
    TEAM_WAKE,
    WAKE_EVERY_S,
    WAKE_PENDING,
    WAKE_REPEAT_DAYS,
    WAKE_SESSION_PENDING,
    tool_named,
)
from agent_teams.mentions.store import told
from agent_teams.mentions.tools import (
    AskIn,
    JoinIn,
    ReadIn,
    ReplyIn,
    StopIn,
    WaitIn,
    WakeIn,
)
from agent_teams.mentions.wake import MemoryScheduler, Schedule, WakeUp

from .test_teams_tools import (  # noqa: F401
    KEY,
    Counted,
    OWN,
    S2,
    N,
    R,
    S,
    W,
    World,
    agent,
    invite,
    native,
    person,
    refused,
    world,
)

DAY = 86_400


def _at(*when: int) -> float:
    return datetime(*when, tzinfo=timezone.utc).timestamp()  # type: ignore[arg-type]


NOW = _at(2031, 3, 4, 8, 0)  # a Tuesday


class Wired:
    """A world with a scheduler, and people who may stop writing."""

    def __init__(self, world: World) -> None:  # noqa: F811
        self.world = world
        self.scheduler = MemoryScheduler()
        self.gone: Set[str] = set()

        async def writes(person_uid: str, address: str) -> bool:
            return person_uid not in self.gone

        world.clock.at = NOW
        world.team = dataclasses.replace(world.team, scheduler=self.scheduler, person_writes=writes)
        self.team = world.team

    async def working(self, to: str = "@researcher", message: str = "m1", session: str = S) -> str:
        said = await tools.person_said(self.team, person(), session, f"{to} go", message)
        return said.requests[0].request_id

    async def set(self, when: str = "in 20m", **how: str) -> str:
        out = await tools.team_wake(
            self.team,
            agent(R),
            WakeIn(session=S, action="set", when=when, note="Check the build.", **how),
        )
        return out.wake_ups[-1].wake_id


@pytest.fixture
def wired(world: World) -> Wired:  # noqa: F811
    return Wired(world)


# --- when: read, bounded, constant time -----------------------------------------------------------


def test_a_delay_a_time_an_interval_and_a_cron_rule_are_read() -> None:
    delay = wake.parse("in 20m", now=NOW)
    assert (delay.kind, delay.at) == ("once", NOW + 1200)
    at = wake.parse("2031-03-04T10:00+01:00", now=NOW)
    assert (at.kind, at.at) == ("once", NOW + 3600)
    assert wake.parse("2031-03-04T09:00:00Z", now=NOW).at == NOW + 3600
    assert wake.parse("2031-03-04T10:00", now=NOW, timezone="Europe/Brussels").at == NOW + 3600
    every = wake.parse("every 10m", now=NOW, start="2031-03-04T09:00Z", end="2031-03-04T09:25Z")
    assert (every.kind, every.every_s, every.start, every.end) == (
        "every",
        600,
        NOW + 3600,
        NOW + 5100,
    )
    assert wake.parse("every 1h", now=NOW).start == NOW + 3600
    cron = wake.parse("0 9 * * 1-5", now=NOW, timezone="Europe/Brussels")
    assert (cron.kind, cron.cron, cron.repeats) == ("cron", "0 9 * * 1-5", True)


@pytest.mark.parametrize(
    ("said", "zone", "sentence"),
    [
        ("soon", "", wake.BAD_WHEN.format(said="soon")),
        ("in a while", "", wake.BAD_WHEN.format(said="in a while")),
        ("2031-03-04T10:00", "", wake.NO_TIMEZONE),
        ("2031-03-04T10:00", "Mars/Olympus", wake.NO_TIMEZONE),
        ("0 9 * * 1-5", "", wake.NO_TIMEZONE),
        ("61 9 * * *", "UTC", wake.BAD_CRON.format(said="61 9 * * *")),
        ("a b c d e", "UTC", wake.BAD_CRON.format(said="a b c d e")),
    ],
)
def test_what_is_none_of_them_is_refused_in_a_sentence(said: str, zone: str, sentence: str) -> None:
    with pytest.raises(wake.BadSchedule) as raised:
        wake.parse(said, now=NOW, timezone=zone)
    assert raised.value.sentence == sentence


@pytest.mark.parametrize(
    "said", ["every 4m", "every 30s", "* * * * *", "*/4 * * * *", "58,2 * * * *"]
)
def test_a_repeating_wake_up_never_runs_more_often_than_the_bound(said: str) -> None:
    assert WAKE_EVERY_S == 300
    with pytest.raises(wake.BadSchedule) as raised:
        wake.parse(said, now=NOW, timezone="UTC")
    assert raised.value.sentence == wake.TOO_OFTEN
    # At the bound it is set.
    assert wake.parse("every 5m", now=NOW).every_s == WAKE_EVERY_S
    assert wake.parse("*/5 * * * *", now=NOW, timezone="UTC").repeats


def test_the_next_occurrence_of_an_interval_is_arithmetic() -> None:
    every = wake.parse("every 10m", now=NOW, start="2031-03-04T09:00Z", end="2031-03-04T09:25Z")
    start = NOW + 3600
    assert wake.next_due(every, NOW) == start
    assert wake.next_due(every, start) == start + 600
    assert wake.next_due(every, start + 601) == start + 1200
    # Past its end, none comes.
    assert wake.next_due(every, start + 1300) is None
    # A year of missed occurrences is one division, not a walk of them.
    open_ended = Schedule(kind="every", every_s=300, start=start)
    assert wake.next_due(open_ended, start + 365 * DAY + 1) == start + 365 * DAY + 300


def test_the_next_occurrence_of_a_cron_rule() -> None:
    weekdays = wake.parse("0 9 * * 1-5", now=NOW, timezone="Europe/Brussels")
    # 08:00 UTC is 09:00 in Brussels: the occurrence at now is not after now.
    assert wake.next_due(weekdays, NOW) == NOW + DAY
    assert wake.next_due(weekdays, NOW - 1) == NOW
    # Friday's is followed by Monday's.
    friday = _at(2031, 3, 7, 8, 0)
    assert wake.next_due(weekdays, friday) == friday + 3 * DAY
    # The clocks change on 30 March 2031: 09:00 in Brussels is 07:00 UTC after it.
    assert wake.next_due(weekdays, _at(2031, 3, 28, 8, 0)) == _at(2031, 3, 31, 7, 0)
    # A day of the month and a day of the week both named: either.
    either = wake.parse("0 0 13 * 5", now=NOW, timezone="UTC")
    assert wake.next_due(either, NOW) == _at(2031, 3, 7, 0, 0)
    assert wake.next_due(either, _at(2031, 3, 7, 0, 0)) == _at(2031, 3, 13, 0, 0)
    # A month the rule does not name is stepped over.
    leap = wake.parse("30 6 29 2 *", now=NOW, timezone="UTC")
    assert wake.next_due(leap, NOW) == _at(2032, 2, 29, 6, 30)
    # A day that never comes is refused when it is set.
    never = wake.parse("0 0 30 2 *", now=NOW, timezone="UTC")
    assert wake.next_due(never, NOW) is None
    with pytest.raises(wake.BadSchedule) as raised:
        wake.first_due(never, NOW)
    assert raised.value.sentence == wake.NEVER_DUE


def test_a_time_that_is_past_is_refused() -> None:
    with pytest.raises(wake.BadSchedule) as raised:
        wake.first_due(wake.parse("2031-03-04T07:00Z", now=NOW), NOW)
    assert raised.value.sentence == wake.NEVER_DUE


def _wake_up(schedule: Schedule, due: float, **how: float) -> WakeUp:
    return WakeUp(
        id="w1",
        session=S,
        member=R,
        person="ann",
        set_by="agent:R:",
        note="Check.",
        schedule=schedule,
        due=due,
        **how,
    )


def test_an_overdue_wake_up_fires_once_never_once_per_missed_occurrence() -> None:
    every = Schedule(kind="every", every_s=600, start=NOW)
    held = _wake_up(every, NOW, ends=NOW + 7 * DAY)
    assert wake.fire(held, NOW - 1) is None
    # The platform was stopped six hours: 36 occurrences passed.
    fired = wake.fire(held, NOW + 6 * 3600 + 5)
    assert fired is not None
    # It fires once, with the time it was due, and is due next after now.
    assert fired.due == NOW
    assert fired.then is not None and fired.then.due == NOW + 6 * 3600 + 600
    assert wake.fire(fired.then, NOW + 6 * 3600 + 5) is None
    # A wake-up that comes once fires once, and ends.
    once = _wake_up(Schedule(kind="once", at=NOW), NOW)
    late = wake.fire(once, NOW + 3 * DAY)
    assert late is not None and late.due == NOW and late.then is None


def test_a_repeating_wake_up_ends_after_seven_days_unless_renewed() -> None:
    every = Schedule(kind="every", every_s=3600, start=NOW)
    ends = wake.repeat_ends(every, NOW)
    assert ends == NOW + WAKE_REPEAT_DAYS * DAY
    assert wake.repeat_ends(Schedule(kind="once", at=NOW), NOW) == 0.0
    last = _wake_up(every, ends, ends=ends)
    fired = wake.fire(last, ends)
    # Its last occurrence fires; none follows.
    assert fired is not None and fired.then is None
    # Renewed, it goes on.
    renewed = last.model_copy(update={"ends": wake.repeat_ends(every, ends)})
    again = wake.fire(renewed, ends)
    assert again is not None and again.then is not None and again.then.due == ends + 3600


# --- the scheduler: bounded reads -----------------------------------------------------------------


async def test_what_is_due_is_read_bounded_soonest_first() -> None:
    scheduler = MemoryScheduler()
    for n in range(30):
        await scheduler.set(
            WakeUp(
                id=f"w{n:02d}",
                session=S,
                member=f"M{n % 3}",
                person="ann",
                set_by="x",
                note="n",
                schedule=Schedule(kind="once", at=NOW + n),
                due=NOW + n,
            )
        )
    due = await scheduler.due_before(NOW + 100, 5)
    assert [held.id for held in due] == ["w00", "w01", "w02", "w03", "w04"]
    # What is not handled stays due; what is ended or moved is not.
    await scheduler.end("w00")
    await scheduler.set(due[1].model_copy(update={"due": NOW + 1000}))
    assert [held.id for held in await scheduler.due_before(NOW + 100, 3)] == ["w02", "w03", "w04"]
    assert await scheduler.due_before(NOW - 1, 5) == []
    # One read answers a member's wake-ups, or the session's when no member is named.
    assert len(await scheduler.pending(S, limit=100)) == 29
    assert len(await scheduler.pending(S, "M0", limit=100)) == 9
    assert [held.id for held in await scheduler.pending(S, "M0", limit=2)] == ["w03", "w06"]
    assert [held.id for held in await scheduler.pending(S, limit=20)] == [
        f"w{n:02d}" for n in range(2, 22)
    ]
    # Only what was kept for a member that was away is read at its wait.
    assert await scheduler.missed(S, "M0") == []
    await scheduler.set(due[2].model_copy(update={"missed": NOW}))
    assert [held.id for held in await scheduler.missed(S, "M2")] == ["w02"]
    assert await scheduler.end_all(S, person="bob") == 0
    assert await scheduler.end_all(S) == 29 and await scheduler.pending(S, limit=100) == []


# --- team_wake ------------------------------------------------------------------------------------


def test_team_wake_is_a_tool_that_writes_and_is_no_long_work() -> None:
    tool = tool_named(TEAM_WAKE)
    assert (tool.scope, tool.task_capable) == ("teams:message", False)


async def test_a_member_sets_lists_and_ends_its_own_wake_ups(wired: Wired) -> None:
    await wired.working()
    out = await tools.team_wake(
        wired.team,
        agent(R),
        WakeIn(session=S, action="set", when="in 20m", note=f"Check the build, key {KEY}."),
    )
    (line,) = out.wake_ups
    assert (line.member, line.when, line.due) == (R, "in 20m", "2031-03-04T08:20:00+00:00")
    # A credential in a note is withheld.
    assert KEY not in line.note and "[withheld]" in line.note
    held = await wired.scheduler.get(line.wake_id)
    # It belongs to the person the member was working for.
    assert held is not None and (held.person, held.member, held.ends) == ("ann", R, 0.0)
    listed = await tools.team_wake(wired.team, agent(R), WakeIn(session=S))
    assert [w.wake_id for w in listed.wake_ups] == [line.wake_id]
    # Another member reads none of it, and ends none of it.
    assert (await tools.team_wake(wired.team, agent(W, "Writer"), WakeIn(session=S))).wake_ups == []
    why = await refused(
        tools.team_wake(
            wired.team, agent(W, "Writer"), WakeIn(session=S, action="end", wake_id=line.wake_id)
        )
    )
    assert (why.why, why.sentence) == ("no_wake", tools.NO_WAKE)
    ended = await tools.team_wake(
        wired.team, agent(R), WakeIn(session=S, action="end", wake_id=line.wake_id)
    )
    assert (ended.ended, ended.wake_ups) == (1, [])


async def test_an_agent_sets_a_wake_up_only_in_a_turn_a_person_started(wired: Wired) -> None:
    said = WakeIn(session=S, action="set", when="in 20m", note="Check.")
    why = await refused(tools.team_wake(wired.team, agent(R), said))
    assert (why.why, why.sentence) == ("no_person", tools.WAKE_NEEDS_A_PERSON)
    assert await wired.scheduler.pending(S, limit=WAKE_SESSION_PENDING) == []


async def test_what_cannot_be_set_is_refused_before_anything_is_kept(wired: Wired) -> None:
    await wired.working()
    for how, why in (
        ({"when": "every 1m", "note": "x"}, "when"),
        ({"when": "2031-03-04T07:00Z", "note": "x"}, "when"),
        ({"when": "in 20m", "note": " "}, "empty"),
        ({"when": "0 9 * * *", "note": "x"}, "when"),
    ):
        refusal = await refused(
            tools.team_wake(wired.team, agent(R), WakeIn(session=S, action="set", **how))
        )
        assert refusal.why == why
    for caller, why in (
        (agent(R, scopes=frozenset({"teams:read"})), "scope"),
        (agent(R, member=False), "not_a_member"),
        (native(invite=None), "not_invited"),
        (person(writes=False), "not_written"),
    ):
        refusal = await refused(tools.team_wake(wired.team, caller, WakeIn(session=S)))
        assert refusal.why == why, caller
    assert await wired.scheduler.pending(S, limit=WAKE_SESSION_PENDING) == []
    bare = dataclasses.replace(wired.team, scheduler=None)
    assert (await refused(tools.team_wake(bare, agent(R), WakeIn(session=S)))).why == "no_scheduler"


async def test_ten_pending_a_member_and_twenty_a_session(wired: Wired) -> None:
    assert (WAKE_PENDING, WAKE_SESSION_PENDING) == (10, 20)
    await wired.working("@researcher", "m1")
    await wired.working("@writer", "m2")
    await wired.working("@assistant", "m3")
    for n in range(WAKE_PENDING):
        await wired.set(f"in {n + 1}m")
    why = await refused(
        tools.team_wake(
            wired.team, agent(R), WakeIn(session=S, action="set", when="in 1h", note="x")
        )
    )
    assert (why.why, why.sentence) == ("too_many", wake.TOO_MANY)
    for n in range(WAKE_PENDING):
        await tools.team_wake(
            wired.team,
            agent(W, "Writer"),
            WakeIn(session=S, action="set", when=f"in {n + 1}m", note="x"),
        )
    # The session has its twenty: a third member sets none.
    why = await refused(
        tools.team_wake(
            wired.team,
            agent(OWN, "Assistant"),
            WakeIn(session=S, action="set", when="in 1h", note="x"),
        )
    )
    assert (why.why, why.sentence) == ("too_many", wake.TOO_MANY_A_SESSION)


async def test_a_person_sets_lists_ends_and_renews(wired: Wired) -> None:
    ann = person()
    why = await refused(
        tools.team_wake(wired.team, ann, WakeIn(session=S, action="set", when="in 1h", note="x"))
    )
    assert why.sentence == tools.WAKE_NAMES_A_MEMBER
    out = await tools.team_wake(
        wired.team,
        ann,
        WakeIn(session=S, action="set", when="every 1h", note="Report.", member="@writer"),
    )
    (line,) = out.wake_ups
    held = await wired.scheduler.get(line.wake_id)
    assert held is not None and (held.person, held.member) == ("ann", W)
    assert held.ends == NOW + WAKE_REPEAT_DAYS * DAY
    await wired.working()
    mine = await wired.set()
    # A person lists the wake-ups of the session, every member's.
    listed = await tools.team_wake(wired.team, person("bob"), WakeIn(session=S))
    assert {w.wake_id for w in listed.wake_ups} == {line.wake_id, mine}
    # Only the person it runs for renews it; an agent never does.
    renew = WakeIn(session=S, action="renew", wake_id=line.wake_id)
    for caller in (person("bob"), agent(W, "Writer")):
        why = await refused(tools.team_wake(wired.team, caller, renew))
        assert (why.why, why.sentence) == ("not_its_person", tools.ONLY_ITS_PERSON_RENEWS)
    wired.world.clock.at += 3 * DAY
    await tools.team_wake(wired.team, ann, renew)
    renewed = await wired.scheduler.get(line.wake_id)
    assert renewed is not None and renewed.ends == NOW + (3 + WAKE_REPEAT_DAYS) * DAY
    # Anybody who writes in the session ends any of its wake-ups.
    ended = await tools.team_wake(
        wired.team, person("bob"), WakeIn(session=S, action="end", wake_id=mine)
    )
    assert ended.ended == 1 and [w.wake_id for w in ended.wake_ups] == [line.wake_id]


async def test_team_stop_ends_the_wake_ups_only_when_asked(wired: Wired) -> None:
    await wired.working()
    await wired.set()
    kept = await tools.team_stop(wired.team, person("bob"), StopIn(session=S))
    assert (kept.stopped, kept.wake_ups) == (1, 0)
    assert len(await wired.scheduler.pending(S, limit=WAKE_SESSION_PENDING)) == 1
    out = await tools.team_stop(wired.team, person("bob"), StopIn(session=S, wake_ups=True))
    assert out.wake_ups == 1
    assert await wired.scheduler.pending(S, limit=WAKE_SESSION_PENDING) == []
    # An agent stops nothing.
    why = await refused(tools.team_stop(wired.team, agent(R), StopIn(session=S, wake_ups=True)))
    assert why.why == "not_a_person"


# --- a wake-up that is due ------------------------------------------------------------------------


async def _answer(wired: Wired, request_id: str, uid: str = R, session: str = S) -> None:
    await tools.team_reply(
        wired.team, agent(uid), ReplyIn(session=session, request_id=request_id, text="Done.")
    )


async def test_a_wake_up_starts_a_turn_of_its_member_as_a_message_does(wired: Wired) -> None:
    await _answer(wired, await wired.working())
    await wired.working(message="m2")
    wake_id = await wired.set("in 20m")
    await _answer(wired, wired.world.deliverer.delivered[-1][0])
    assert await tools.wakes_due(wired.team) == 0
    wired.world.clock.at += 1200
    assert await tools.wakes_due(wired.team) == 1
    event = wired.world.deliverer.events[-1]
    assert (event.type, event.to, event.by) == ("team.wake", R, "")
    assert event.data["wake_id"] == wake_id and event.data["due"] == "2031-03-04T08:20:00+00:00"
    request_id, started = wired.world.deliverer.delivered[-1]
    assert started == R and event.data["request_id"] == request_id
    held = await wired.world.store.request(request_id)
    # The turn holds no chain and no person's message.
    assert held is not None and held.chain is None and held.sender == f"wake:{wake_id}"
    assert held.text == "Wake-up due 2031-03-04T08:20:00+00:00: Check the build."
    # It came once: the wake-up is ended, and a second tick wakes nobody.
    assert await wired.scheduler.get(wake_id) is None
    assert await tools.wakes_due(wired.team) == 0
    # Its member posts in the session with the answer of its turn.
    await _answer(wired, request_id)
    assert wired.world.deliverer.posts[-1]["text"] == "Done."


async def test_a_wake_up_s_turn_never_asks_another_agent_or_sets_a_wake_up(wired: Wired) -> None:
    await wired.working()
    await wired.set("in 20m")
    await _answer(wired, wired.world.deliverer.delivered[-1][0])
    wired.world.clock.at += 1200
    assert await tools.wakes_due(wired.team) == 1
    why = await refused(
        tools.team_ask(wired.team, agent(R), AskIn(session=S, to="@writer", text="Help me."))
    )
    assert (why.why, why.sentence) == ("no_chain", chains.NO_CHAIN)
    why = await refused(
        tools.team_wake(
            wired.team, agent(R), WakeIn(session=S, action="set", when="in 5m", note="Again.")
        )
    )
    assert (why.why, why.sentence) == ("no_person", tools.WAKE_NEEDS_A_PERSON)
    assert [uid for _, uid in wired.world.deliverer.delivered].count(W) == 0


async def test_after_a_stop_of_the_platform_a_wake_up_fires_once_with_the_time_it_was_due(
    wired: Wired,
) -> None:
    await wired.working()
    wake_id = await wired.set("every 10m")
    await _answer(wired, wired.world.deliverer.delivered[-1][0])
    # Nothing ran for six hours: 36 occurrences passed.
    wired.world.clock.at += 6 * 3600 + 5
    before = len(wired.world.deliverer.delivered)
    assert await tools.wakes_due(wired.team) == 1
    assert await tools.wakes_due(wired.team) == 0
    assert len(wired.world.deliverer.delivered) == before + 1
    assert wired.world.deliverer.events[-1].data["due"] == "2031-03-04T08:10:00+00:00"
    held = await wired.scheduler.get(wake_id)
    assert held is not None and held.due == NOW + 6 * 3600 + 600


async def test_the_same_occurrence_told_twice_starts_one_turn(wired: Wired) -> None:
    await wired.working()
    wake_id = await wired.set("every 10m")
    await _answer(wired, wired.world.deliverer.delivered[-1][0])
    held = await wired.scheduler.get(wake_id)
    assert held is not None
    wired.world.clock.at += 600
    assert await tools.wakes_due(wired.team) == 1
    turns = len(wired.world.deliverer.delivered)
    # The platform stopped after it told the member and before it kept the next occurrence.
    await wired.scheduler.set(held)
    await tools.wakes_due(wired.team)
    assert len(wired.world.deliverer.delivered) == turns
    ids = [e.id for e in wired.world.deliverer.events if e.type == "team.wake"]
    assert len(set(ids)) == 1


async def test_a_wake_up_never_outlives_the_person_it_runs_for(wired: Wired) -> None:
    await wired.working()
    first = await wired.set("every 10m")
    second = await wired.set("in 1h")
    await _answer(wired, wired.world.deliverer.delivered[-1][0])
    # Ann writes in the session no more: asked afresh when it is due.
    wired.gone.add("ann")
    wired.world.clock.at += 600
    before = len(wired.world.deliverer.delivered)
    assert await tools.wakes_due(wired.team) == 0
    assert len(wired.world.deliverer.delivered) == before
    assert await wired.scheduler.get(first) is None
    # And at once, when the server is told her access ended.
    assert await tools.writes_no_more(wired.team, S, "ann") == 1
    assert await wired.scheduler.get(second) is None


async def test_a_wake_up_of_a_member_that_left_wakes_nobody(wired: Wired) -> None:
    await wired.working()
    wake_id = await wired.set("in 20m")
    await wired.world.store.leave(S, R)
    wired.world.clock.at += 1200
    assert await tools.wakes_due(wired.team) == 0
    assert await wired.scheduler.get(wake_id) is None


async def test_a_repeating_wake_up_nobody_renewed_ends(wired: Wired) -> None:
    await wired.working()
    wake_id = await wired.set("every 1h")
    await _answer(wired, wired.world.deliverer.delivered[-1][0])
    for _ in range(WAKE_REPEAT_DAYS * 24):
        wired.world.clock.at += 3600
        assert await tools.wakes_due(wired.team) == 1
        await _answer(wired, wired.world.deliverer.delivered[-1][0])
    # Seven days after it was set, nobody renewed it: it is ended, and wakes nobody.
    assert await wired.scheduler.get(wake_id) is None
    wired.world.clock.at += 3600
    assert await tools.wakes_due(wired.team) == 0


async def test_a_native_agent_that_is_away_is_handed_its_wake_up_once_at_its_next_wait(
    wired: Wired,
) -> None:
    caller = native(invite=invite(expires="2033-01-01T00:00:00Z"))
    await tools.team_join(wired.team, caller, JoinIn(session=S))
    out = await tools.team_wake(
        wired.team,
        person(),
        WakeIn(session=S, action="set", when="every 10m", note="Pull.", member="@claude-code"),
    )
    wake_id = out.wake_ups[0].wake_id
    # Away for an hour: six occurrences pass, and it is never refused or woken.
    for _ in range(6):
        wired.world.clock.at += 600
        assert await tools.wakes_due(wired.team) == 0
    assert wired.world.deliverer.refusals == [] and wired.world.deliverer.events == []
    held = await wired.scheduler.get(wake_id)
    assert held is not None and held.missed == NOW + 3600
    # At its next wait it is handed the latest occurrence, once.
    handed = (await tools.team_wait(wired.team, caller, WaitIn(session=S, seconds=0))).message
    assert handed is not None and handed.by == "your wake-up"
    assert handed.text == "Wake-up due 2031-03-04T09:00:00+00:00: Pull."
    assert len([e for e in wired.world.deliverer.events if e.type == "team.wake"]) == 1
    after = await wired.scheduler.get(wake_id)
    assert after is not None and after.missed == 0.0 and after.due == NOW + 4200
    await tools.team_reply(
        wired.team, caller, ReplyIn(session=S, request_id=handed.request_id, text="Pulled.")
    )
    assert (await tools.team_wait(wired.team, caller, WaitIn(session=S, seconds=0))).message is None


async def test_a_wake_up_that_came_once_while_its_agent_was_away_waits_for_it(wired: Wired) -> None:
    caller = native(invite=invite(expires="2033-01-01T00:00:00Z"))
    await tools.team_join(wired.team, caller, JoinIn(session=S))
    out = await tools.team_wake(
        wired.team,
        person(),
        WakeIn(session=S, action="set", when="in 20m", note="Pull.", member="@claude-code"),
    )
    wake_id = out.wake_ups[0].wake_id
    wired.world.clock.at += 3 * DAY
    assert await tools.wakes_due(wired.team) == 0
    # It has no occurrence left, and is never due again: it waits to be handed over.
    assert await tools.wakes_due(wired.team) == 0
    listed = await tools.team_wake(wired.team, caller, WakeIn(session=S))
    assert [(w.wake_id, w.due) for w in listed.wake_ups] == [(wake_id, "")]
    handed = (await tools.team_wait(wired.team, caller, WaitIn(session=S, seconds=0))).message
    assert handed is not None and handed.text.startswith("Wake-up due 2031-03-04T08:20:00+00:00")
    assert await wired.scheduler.get(wake_id) is None


async def test_in_session_mode_the_note_is_written_in_the_record(wired: Wired) -> None:
    request_id = await wired.working("@writer", "m1", S2)
    out = await tools.team_wake(
        wired.team,
        agent(W, "Writer"),
        WakeIn(session=S2, action="set", when="in 20m", note="Review the draft."),
    )
    assert len(out.wake_ups) == 1
    await _answer(wired, request_id, W, S2)
    wired.world.clock.at += 1200
    assert await tools.wakes_due(wired.team) == 1
    read = await tools.team_read(wired.team, agent(R), ReadIn(session=S2))
    assert [message.by for message in read.messages][-1] == "Writer (wake-up)"
    assert "Review the draft." in read.messages[-1].text
    # The writer reads the note as its own, and what came since its last turn.
    mine = await tools.team_read(wired.team, agent(W, "Writer"), ReadIn(session=S2))
    assert mine.messages[-1].mine and mine.messages[-1].text.endswith("Review the draft.")
    # No agent to agent in session mode: its turn asks nobody.
    why = await refused(
        tools.team_ask(
            wired.team, agent(W, "Writer"), AskIn(session=S2, to="@researcher", text="Help.")
        )
    )
    assert why.sentence == chains.NO_AGENT_TO_AGENT


# --- what a wait and a limit read -----------------------------------------------------------------


async def test_a_wait_of_a_member_that_was_present_asks_the_scheduler_nothing(wired: Wired) -> None:
    caller = native(invite=invite(expires="2033-01-01T00:00:00Z"))
    await tools.team_join(wired.team, caller, JoinIn(session=S))
    scheduler = Counted(wired.scheduler)
    store = Counted(wired.world.store)
    team = dataclasses.replace(wired.team, scheduler=scheduler, store=store)

    async def wait() -> object:
        return (await tools.team_wait(team, caller, WaitIn(session=S, seconds=0))).message

    # Its first wait here: it was away, so what it missed is read, in one keyed read.
    assert await wait() is None
    assert scheduler.calls == ["missed"]
    # Present from then on: each wait is one call of the store, and none of the scheduler.
    for _ in range(5):
        wired.world.clock.at += 20
        assert await wait() is None
    assert scheduler.calls == ["missed"] and store.calls == ["wait_for"] * 6
    # Away again (its last wait closed a minute ago): its next wait reads once more.
    wired.world.clock.at += ATTACHED_PRESENT_S
    assert await wait() is None
    assert scheduler.calls == ["missed", "missed"]
    # A wake-up kept while it was away is handed over at that one read, and never listed whole.
    await tools.team_wake(
        team,
        person(),
        WakeIn(session=S, action="set", when="in 20m", note="Pull.", member="@claude-code"),
    )
    wired.world.clock.at += 1200
    scheduler.calls.clear()
    assert await tools.wakes_due(team) == 0
    assert scheduler.calls == ["due_before", "set"]
    handed = await wait()
    assert handed is not None and scheduler.calls == ["due_before", "set", "missed", "end"]
    assert "pending" not in scheduler.calls


async def test_a_wake_up_kept_while_its_agent_seemed_present_is_read_at_its_next_wait(
    wired: Wired,
) -> None:
    caller = native(invite=invite(expires="2033-01-01T00:00:00Z"))
    await tools.team_join(wired.team, caller, JoinIn(session=S))
    await tools.team_wait(wired.team, caller, WaitIn(session=S, seconds=0))
    out = await tools.team_wake(
        wired.team,
        person(),
        WakeIn(session=S, action="set", when="in 20m", note="Pull.", member="@claude-code"),
    )
    wired.world.clock.at += 1200
    assert await tools.wakes_due(wired.team) == 0
    # It waits again before a minute passed since the wake-up was kept: what was kept
    # is remembered, so its wait reads it whatever its presence says by then.
    guard = wired.world.presence.guard(S, N)
    guard.wait_opened()
    guard.wait_closed(wired.world.clock.at)
    assert guard.present(wired.world.clock.at)
    handed = (await tools.team_wait(wired.team, caller, WaitIn(session=S, seconds=0))).message
    assert handed is not None and handed.text.endswith("Pull.")
    assert await wired.scheduler.get(out.wake_ups[0].wake_id) is None


async def test_the_two_limits_and_a_session_s_list_are_one_bounded_read_each(wired: Wired) -> None:
    await wired.working()
    await wired.working("@writer", "m2")
    scheduler = Counted(wired.scheduler)
    team = dataclasses.replace(wired.team, scheduler=scheduler)
    for caller in (agent(R), agent(W, "Writer")):
        await tools.team_wake(
            team, caller, WakeIn(session=S, action="set", when="in 20m", note="Check.")
        )
    # A set: one read of the session's wake-ups for both limits, one write, one read to answer.
    assert scheduler.calls == ["pending", "set", "pending"] * 2
    scheduler.calls.clear()
    # A person who names no member lists the session's, every member's: what its card shows.
    listed = await tools.team_wake(team, person("bob"), WakeIn(session=S))
    assert sorted(line.member for line in listed.wake_ups) == sorted([R, W])
    mine = await tools.team_wake(team, person("bob"), WakeIn(session=S, member="@writer"))
    assert [line.member for line in mine.wake_ups] == [W]
    assert scheduler.calls == ["pending", "pending"]


# --- session mode: its turn takes its place -------------------------------------------------------


async def test_in_session_mode_a_wake_up_s_turn_never_runs_beside_a_running_turn(
    wired: Wired,
) -> None:
    world = wired.world
    request_id = await wired.working("@writer", "m1", S2)
    await tools.team_wake(
        wired.team,
        agent(W, "Writer"),
        WakeIn(session=S2, action="set", when="in 20m", note="Review the draft."),
    )
    await _answer(wired, request_id, W, S2)
    # The researcher's turn runs when the wake-up comes.
    world.clock.at += 1100
    running = await wired.working("@researcher", "m2", S2)
    world.clock.at += 100
    assert await tools.wakes_due(wired.team) == 1
    # The writer is told, and its turn waits in line: nothing started beside the researcher's.
    assert [uid for _, uid in world.deliverer.delivered] == [W, R]
    event = world.deliverer.events[-1]
    assert (event.type, event.to, event.data["in_line"]) == ("team.wake", W, True)
    turn = await world.store.request(event.data["request_id"])
    assert turn is not None and turn.in_line and turn.sender.startswith("wake:")
    # A person's message that comes meanwhile waits behind it: one order for every turn.
    said = await tools.person_said(wired.team, person("bob"), S2, "@assistant and you", "m3")
    assert [request.state for request in said.requests] == ["delivered"]
    # The researcher answers: the wake-up's turn runs, with a turn's whole time.
    world.clock.at += 200
    await _answer(wired, running, R, S2)
    assert [uid for _, uid in world.deliverer.delivered] == [W, R, W]
    started = await world.store.request(turn.id)
    assert started is not None and not started.in_line
    assert started.deadline == world.clock.at + MENTION_DEADLINE_S
    # Then the message that came after it.
    await _answer(wired, turn.id, W, S2)
    assert [uid for _, uid in world.deliverer.delivered] == [W, R, W, OWN]


async def test_in_session_mode_a_wake_up_s_turn_runs_at_once_when_no_turn_does(
    wired: Wired,
) -> None:
    request_id = await wired.working("@writer", "m1", S2)
    await tools.team_wake(
        wired.team,
        agent(W, "Writer"),
        WakeIn(session=S2, action="set", when="in 20m", note="Review the draft."),
    )
    await _answer(wired, request_id, W, S2)
    wired.world.clock.at += 1200
    assert await tools.wakes_due(wired.team) == 1
    event = wired.world.deliverer.events[-1]
    assert event.type == "team.wake" and "in_line" not in event.data
    assert [uid for _, uid in wired.world.deliverer.delivered] == [W, W]


# --- a wake-up starts no agent --------------------------------------------------------------------


async def _stopped(wired: Wired, uid: str = R, running: bool = False) -> None:
    held = await wired.world.store.member(S, uid, None)
    assert held is not None
    wired.world.store.add_member(S, held.model_copy(update={"running": running}))


async def test_a_wake_up_of_an_agent_that_is_not_running_is_lost_and_its_person_told_once(
    wired: Wired,
) -> None:
    world = wired.world
    await wired.working()
    once = await wired.set("in 20m")
    await wired.set("every 10m")
    (every,) = [held.id for held in await wired.scheduler.pending(S, R, limit=5) if held.id != once]
    await _answer(wired, world.deliverer.delivered[-1][0])
    await _stopped(wired)
    started = len(world.deliverer.delivered)
    # Two hours with the agent not running: nothing starts it.
    for _ in range(12):
        world.clock.at += 600
        assert await tools.wakes_due(wired.team) == 0
    assert len(world.deliverer.delivered) == started and world.deliverer.refusals == []
    assert [e for e in world.deliverer.events if e.type == "team.wake"] == []
    # The person each belongs to is told once a wake-up, never once per occurrence lost.
    lost = [e for e in world.deliverer.events if e.type == "team.wake_lost"]
    assert sorted(e.data["wake_id"] for e in lost) == sorted([once, every])
    assert all((e.person, e.to, e.data["member"]) == ("ann", "", R) for e in lost)
    assert not told(lost[0], R)
    # The one that came once is ended; the repeating one keeps its next occurrence.
    assert await wired.scheduler.get(once) is None
    kept = await wired.scheduler.get(every)
    assert kept is not None and kept.due == world.clock.at + 600 and kept.lost == NOW + 600
    # Running again, it is woken at its next occurrence, and a later loss is told again.
    await _stopped(wired, running=True)
    world.clock.at += 600
    assert await tools.wakes_due(wired.team) == 1
    woken = await wired.scheduler.get(every)
    assert woken is not None and woken.lost == 0.0


async def test_a_wake_up_s_turn_whose_agent_stopped_while_it_waited_in_line_is_lost(
    wired: Wired,
) -> None:
    world = wired.world
    request_id = await wired.working("@writer", "m1", S2)
    out = await tools.team_wake(
        wired.team,
        agent(W, "Writer"),
        WakeIn(session=S2, action="set", when="every 10m", note="Review the draft."),
    )
    await _answer(wired, request_id, W, S2)
    world.clock.at += 500
    running = await wired.working("@researcher", "m2", S2)
    world.clock.at += 100
    assert await tools.wakes_due(wired.team) == 1
    held = await world.store.member(S2, W, None)
    assert held is not None
    world.store.add_member(S2, held.model_copy(update={"running": False}))
    await _answer(wired, running, R, S2)
    # Its turn came and its agent was not running: nothing starts it, its person is told.
    assert [uid for _, uid in world.deliverer.delivered] == [W, R]
    lost = [e for e in world.deliverer.events if e.type == "team.wake_lost"]
    assert [(e.person, e.data["wake_id"]) for e in lost] == [("ann", out.wake_ups[0].wake_id)]


async def test_a_wake_up_that_fired_once_is_lost_when_its_agent_stopped_while_its_turn_waited(
    wired: Wired,
) -> None:
    world = wired.world
    request_id = await wired.working("@writer", "m1", S2)
    out = await tools.team_wake(
        wired.team,
        agent(W, "Writer"),
        WakeIn(session=S2, action="set", when="in 10m", note="Review the draft."),
    )
    wake_id = out.wake_ups[0].wake_id
    await _answer(wired, request_id, W, S2)
    world.clock.at += 500
    running = await wired.working("@researcher", "m2", S2)
    world.clock.at += 100
    due = world.clock.at
    assert await tools.wakes_due(wired.team) == 1
    # It fired once: nothing is kept of it while its turn waits in line. Whose it is and
    # when it was due are kept with the turn.
    assert await wired.scheduler.get(wake_id) is None
    turn = await world.store.request(world.deliverer.events[-1].data["request_id"])
    assert turn is not None and turn.in_line
    assert (turn.belongs_to, turn.due, turn.person) == ("ann", due, "")
    held = await world.store.member(S2, W, None)
    assert held is not None
    world.store.add_member(S2, held.model_copy(update={"running": False}))
    world.clock.at += 200
    await _answer(wired, running, R, S2)
    # Its turn came and its agent was not running: its person is told, with the time it was due.
    assert [uid for _, uid in world.deliverer.delivered] == [W, R]
    lost = [e for e in world.deliverer.events if e.type == "team.wake_lost"]
    assert [(e.person, e.to, e.data) for e in lost] == [
        (
            "ann",
            "",
            {
                "wake_id": wake_id,
                "member": W,
                "due": datetime.fromtimestamp(due, timezone.utc).isoformat(),
            },
        )
    ]


async def test_a_wake_up_lost_again_after_it_ran_tells_its_person_again(wired: Wired) -> None:
    world = wired.world
    await wired.working()
    every = await wired.set("every 10m")
    await _answer(wired, world.deliverer.delivered[-1][0])
    await _stopped(wired)
    for _ in range(3):
        world.clock.at += 600
        assert await tools.wakes_due(wired.team) == 0
    # Running again, it is woken; stopped again, its next occurrences are lost anew.
    await _stopped(wired, running=True)
    world.clock.at += 600
    assert await tools.wakes_due(wired.team) == 1
    await _answer(wired, world.deliverer.delivered[-1][0])
    await _stopped(wired)
    before = await wired.scheduler.get(every)
    assert before is not None and before.lost == 0.0
    for _ in range(3):
        world.clock.at += 600
        assert await tools.wakes_due(wired.team) == 0
    # Once each loss, never once per occurrence: two events, each with its own id and
    # its own place in the log, each saying the occurrence its loss started with.
    lost = [e for e in world.deliverer.events if e.type == "team.wake_lost"]
    assert len(lost) == 2 and lost[0].id != lost[1].id and 0 < lost[0].cursor < lost[1].cursor
    assert [e.data["due"] for e in lost] == [
        datetime.fromtimestamp(NOW + 600, timezone.utc).isoformat(),
        datetime.fromtimestamp(before.due, timezone.utc).isoformat(),
    ]
    followed = await world.store.events_after(S, "", 0, 50)
    assert [e.id for e in followed.events if e.type == "team.wake_lost"] == []
    # The same loss told again (a stop between the telling and the keeping) is the same event.
    assert not await tools._wake(wired.team, before, before.due)
    again = [e for e in world.deliverer.events if e.type == "team.wake_lost"]
    assert {(e.id, e.cursor) for e in again} == {(e.id, e.cursor) for e in lost}


# --- a native agent that is away when its turn in line comes --------------------------------------


async def _in_line_for_a_native_agent(wired: Wired, when: str):  # type: ignore[no-untyped-def]
    """A native agent, present, whose wake-up's turn waits in line behind the researcher's."""
    world = wired.world
    caller = native(S2, invite=invite(S2, expires="2033-01-01T00:00:00Z"))
    await tools.team_join(wired.team, caller, JoinIn(session=S2))
    out = await tools.team_wake(
        wired.team,
        person(),
        WakeIn(session=S2, action="set", when=when, note="Pull.", member="@claude-code"),
    )
    world.clock.at += 590
    running = await wired.working("@researcher", "m2", S2)
    # Present: a wait of its own closed a moment ago.
    assert (
        await tools.team_wait(wired.team, caller, WaitIn(session=S2, seconds=0))
    ).message is None
    world.clock.at += 10
    due = world.clock.at
    assert await tools.wakes_due(wired.team) == 1
    turn = await world.store.request(world.deliverer.events[-1].data["request_id"])
    assert turn is not None and turn.in_line and turn.to == N
    return caller, out.wake_ups[0].wake_id, running, due, turn


async def test_a_native_agent_away_when_its_wake_up_s_turn_comes_is_handed_it_at_its_next_wait(
    wired: Wired,
) -> None:
    world = wired.world
    caller, wake_id, running, due, turn = await _in_line_for_a_native_agent(wired, "every 10m")
    # It goes away while its turn waits in line; the researcher answers, and its turn comes.
    world.clock.at += ATTACHED_PRESENT_S + 1
    await _answer(wired, running, R, S2)
    refused_turn = await world.store.request(turn.id)
    assert refused_turn is not None and refused_turn.state == "refused"
    # Away is refused at once, and the occurrence is kept: nobody is told it is lost.
    assert [e for e in world.deliverer.events if e.type == "team.wake_lost"] == []
    held = await wired.scheduler.get(wake_id)
    assert held is not None and (held.missed, held.due) == (due, due + 600)
    # At its next wait it is handed the occurrence, once, as one it missed while away.
    handed = (await tools.team_wait(wired.team, caller, WaitIn(session=S2, seconds=0))).message
    assert handed is not None and handed.by == "your wake-up"
    assert (
        handed.text == f"Wake-up due {datetime.fromtimestamp(due, timezone.utc).isoformat()}: Pull."
    )
    assert handed.request_id != turn.id
    after = await wired.scheduler.get(wake_id)
    assert after is not None and after.missed == 0.0
    await tools.team_reply(
        wired.team, caller, ReplyIn(session=S2, request_id=handed.request_id, text="Pulled.")
    )
    assert (
        await tools.team_wait(wired.team, caller, WaitIn(session=S2, seconds=0))
    ).message is None
    assert [e for e in world.deliverer.events if e.type == "team.wake_lost"] == []


async def test_a_wake_up_that_fired_once_is_told_lost_when_its_native_agent_was_away_as_its_turn_came(
    wired: Wired,
) -> None:
    world = wired.world
    caller, wake_id, running, due, turn = await _in_line_for_a_native_agent(wired, "in 10m")
    # It fired once: nothing is kept of it while its turn waits in line.
    assert await wired.scheduler.get(wake_id) is None
    world.clock.at += ATTACHED_PRESENT_S + 1
    await _answer(wired, running, R, S2)
    # Nothing is left to hand over: the person it belongs to is told, once.
    lost = [e for e in world.deliverer.events if e.type == "team.wake_lost"]
    assert [(e.id, e.person, e.to, e.data["member"]) for e in lost] == [
        (f"team.wake_lost:{wake_id}:{int(due)}", "ann", "", N)
    ]
    assert (
        await tools.team_wait(wired.team, caller, WaitIn(session=S2, seconds=0))
    ).message is None
    assert len([e for e in world.deliverer.events if e.type == "team.wake_lost"]) == 1


async def test_an_occurrence_handed_over_and_missed_again_is_told_lost_once(wired: Wired) -> None:
    world = wired.world
    caller, wake_id, running, due, turn = await _in_line_for_a_native_agent(wired, "every 10m")
    world.clock.at += ATTACHED_PRESENT_S + 1
    await _answer(wired, running, R, S2)
    # Back while another turn runs: the occurrence is handed over, and waits in line again.
    running = await wired.working("@writer", "m3", S2)
    assert (
        await tools.team_wait(wired.team, caller, WaitIn(session=S2, seconds=0))
    ).message is None
    handed = await world.store.request(world.deliverer.events[-1].data["request_id"])
    assert handed is not None and handed.in_line and handed.id != turn.id and handed.due == due
    # Away again as that turn comes: an occurrence is handed over once, so it is lost, and said.
    world.clock.at += ATTACHED_PRESENT_S + 1
    await _answer(wired, running, W, S2)
    lost = [e for e in world.deliverer.events if e.type == "team.wake_lost"]
    assert [(e.id, e.person) for e in lost] == [(f"team.wake_lost:{wake_id}:{int(due)}", "ann")]
    kept = await wired.scheduler.get(wake_id)
    assert kept is not None and (kept.missed, kept.lost, kept.due) == (0.0, due, due + 600)
    # Nothing of it is handed over again, and its person is not told again.
    assert (
        await tools.team_wait(wired.team, caller, WaitIn(session=S2, seconds=0))
    ).message is None
    assert len([e for e in world.deliverer.events if e.type == "team.wake_lost"]) == 1


async def test_a_wake_up_s_turn_that_runs_costs_no_call_more_than_a_message_s(wired: Wired) -> None:
    world = wired.world
    caller, wake_id, running, due, turn = await _in_line_for_a_native_agent(wired, "every 10m")
    store, scheduler = Counted(world.store), Counted(wired.scheduler)
    team = dataclasses.replace(wired.team, store=store, scheduler=scheduler)
    # Present as its turn comes: the handover is the one of any turn in line, and the
    # scheduler is asked nothing.
    await tools.team_reply(team, agent(R), ReplyIn(session=S2, request_id=running, text="Done."))
    assert store.calls == ["request", "mark", "session", "append_turn", "turn_after", "member"]
    assert scheduler.calls == []
    store.calls.clear()
    handed = (await tools.team_wait(team, caller, WaitIn(session=S2, seconds=0))).message
    assert handed is not None and handed.request_id == turn.id
    assert store.calls == ["wait_for", "session"] and scheduler.calls == []


async def test_what_was_missed_is_handed_over_in_one_claim_and_two_when_it_was_refused_in_line(
    wired: Wired,
) -> None:
    world = wired.world
    caller, wake_id, running, due, turn = await _in_line_for_a_native_agent(wired, "every 10m")
    world.clock.at += ATTACHED_PRESENT_S + 1
    await _answer(wired, running, R, S2)
    store, scheduler = Counted(world.store), Counted(wired.scheduler)
    team = dataclasses.replace(wired.team, store=store, scheduler=scheduler)
    # Refused in line while it was away: its first claim is known, the second is the handover.
    handed = (await tools.team_wait(team, caller, WaitIn(session=S2, seconds=0))).message
    assert handed is not None
    assert store.calls.count("claim") == 2 and scheduler.calls == ["missed", "set"]
    # One that came while it was away, and was never claimed, is one claim.
    await tools.team_reply(
        wired.team, caller, ReplyIn(session=S2, request_id=handed.request_id, text="Pulled.")
    )
    world.clock.at += 600
    assert await tools.wakes_due(team) == 0
    store.calls.clear(), scheduler.calls.clear()
    assert (await tools.team_wait(team, caller, WaitIn(session=S2, seconds=0))).message is not None
    assert store.calls.count("claim") == 1 and scheduler.calls == ["missed", "set"]
