# Copyright (c) 2025-2026 Datalayer, Inc.
#
# BSD 3-Clause License

"""A mention routed to the agent it names, on a stand-in runtime.

Who may be named (ai-agents' list, the runtime's own agents, the attached
agents) is read once per message; each agent named goes one way:
handed to ai-agents in one call, run on the runtime, or told on the session's
socket. What the runtime does with a held session is its own suite's.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

import pytest

from agent_teams.mentions import host as hosting
from agent_teams.mentions import mentionable, relay
from agent_teams.mentions.contract import MAX_MENTIONS, RELAYED

from .mentions_host import StandInHost, StandInSession

OWN = "01JAAAAAAAAAAAAAAAAAAAAAAA"
SESSION = "01JSSSSSSSSSSSSSSSSSSSSSSS"
ADA = SimpleNamespace(kind="person", uid="ada", name="Ada", handle="ada")


def _row(name: str, n: int, **more: Any) -> dict[str, Any]:
    return {
        "agent_uid": f"01J{n:023d}",
        "name": name.title(),
        "mention": f"@{name}",
        "emoji": "🔬",
        "runs_as": {"kind": "user", "handle": "ada"},
        "same_account": True,
        "reach": "runtime",
        **more,
    }


def _listed(*rows: dict[str, Any]) -> list[tuple[str, str]]:
    asked: list[tuple[str, str]] = []

    async def lister(address: str, bearer: str) -> list[dict[str, Any]]:
        asked.append((address, bearer))
        return [dict(row) for row in rows]

    mentionable.use_lister(lister)  # type: ignore[arg-type]
    return asked


async def _relay(live: StandInSession, text: str, caller: Any = ADA) -> None:
    relay.relay_mentions(live, text, caller, "m1")
    while relay._TASKS:
        await asyncio.gather(*list(relay._TASKS))


async def test_a_text_naming_nobody_asks_nothing_of_the_host(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    hosting.forget()

    def none(**_: Any) -> Any:
        raise AssertionError("a host was looked for")

    monkeypatch.setattr("importlib.metadata.entry_points", none)
    relay.relay_mentions(StandInSession(OWN, SESSION), "no name, ada@example.com", ADA, "m1")
    assert not relay._TASKS


async def test_only_a_person_and_never_a_mentions_session_relays(
    mentions_host: StandInHost,
) -> None:
    asked = _listed(_row("researcher", 1))
    live = StandInSession(OWN, SESSION)
    await _relay(live, "@researcher hi", SimpleNamespace(kind="agent", uid="b"))
    live.runs_on = {"kind": RELAYED, "address": "X:Y"}
    await _relay(live, "@researcher hi")
    assert asked == []


async def test_each_agent_named_goes_its_own_way_in_one_read(mentions_host: StandInHost) -> None:
    researcher, local, coder = (
        _row("researcher", 1),
        _row("local", 2),
        _row("coder", 3, reach="attached", same_account=False),
    )
    mentions_host.here = [local]
    mentions_host.attached = [coder]
    mentions_host.context = [{"role": "user", "content": "before", "author": "Ada"}]
    asked = _listed(researcher)
    handed: list[dict[str, Any]] = []

    async def hand_off(address: str, body: dict[str, Any], bearer: str) -> Any:
        handed.append({"address": address, "bearer": bearer, **body})
        yield {"event": "working", "agent_uid": researcher["agent_uid"]}
        yield {
            "event": "answered",
            "agent_uid": researcher["agent_uid"],
            "session": "B:T",
            "text": "found sk-abcdefghijklmnopqrstuvwxyz",
        }

    relay.use(hand_off=hand_off)
    live = StandInSession(OWN, SESSION)
    await _relay(live, "@researcher @local @coder look")

    # One read of who may be named, one call for the agents of other runtimes.
    assert asked == [(live.address, "token-of-ada")]
    assert [call["mentions"] for call in handed] == [[researcher["agent_uid"]]]
    assert handed[0]["context"] == mentions_host.context
    # The runtime's own agent runs there; the attached one is told, never S's messages.
    assert mentions_host.ran_here == [local["agent_uid"]]
    (told,) = mentions_host.delivered
    assert told["to"] == coder["agent_uid"] and "<context>" not in told["text"]
    assert "<mention>\n@researcher @local @coder look\n</mention>" in told["text"]
    # The answer is posted quoted, its credential withheld, stamped as the agent.
    (posted,) = live.posted
    assert "[withheld]" in posted and "sk-abc" not in posted
    assert live.told[0]["uid"] == researcher["agent_uid"] and live.told[0]["kind"] == "agent"
    assert mentions_host.working[-1] == {"ended": researcher["agent_uid"]}
    assert live.refusals() == []


async def test_a_message_runs_each_attached_agent_once(mentions_host: StandInHost) -> None:
    mentions_host.attached = [_row("coder", 3, reach="attached")]
    _listed()
    live = StandInSession(OWN, SESSION)
    await _relay(live, "@coder look")
    await _relay(live, "@coder look")
    assert len(mentions_host.delivered) == 1


async def test_what_is_not_run_is_said_to_the_poster_alone(mentions_host: StandInHost) -> None:
    rows = [_row(f"agent{n}", n) for n in range(MAX_MENTIONS + 1)]
    mentions_host.here = rows
    mentions_host.offline = {"claude-code"}
    mentions_host.takes_attached = False
    mentions_host.attached = [_row("coder", 9, reach="attached")]
    _listed()
    live = StandInSession(OWN, SESSION)
    await _relay(live, " ".join(row["mention"] for row in rows) + " @claude-code @nobody")
    assert len(mentions_host.ran_here) == MAX_MENTIONS
    said = live.refusals()
    assert any(f"at most {MAX_MENTIONS} agents" in sentence for sentence in said)
    # An away agent is refused at once, in its sentence: nothing is held.
    assert "@claude-code is not attached now: it was not run." in said
    assert mentions_host.delivered == []
    assert not any("@nobody" in sentence for sentence in said)
    assert all(op.body["only_for"] == "person:ada" for op in live.ops)

    await _relay(live, "@coder look")
    assert live.refusals()[-1] == (
        "@coder is not attached now, or has too many mentions waiting: try again later."
    )


async def test_who_may_be_named_is_one_list_with_no_mention_twice(
    mentions_host: StandInHost,
) -> None:
    mentions_host.here = [{**_row("researcher", 2), "mention": ""}]
    mentions_host.attached = [_row("researcher", 3, reach="attached")]
    asked = _listed(_row("researcher", 1), _row("writer", 0, agent_uid=OWN))
    live = StandInSession(OWN, SESSION)
    rows = await mentionable.mentionable_for(live, ADA)
    assert sorted(row["mention"] for row in rows) == [
        "@researcher",
        "@researcher-0002",
        "@researcher-ada",
    ]
    # Held: a second read asks nobody; anybody but a person names nobody.
    await mentionable.mentionable_for(live, ADA)
    assert len(asked) == 1
    assert await mentionable.mentionable_for(live, SimpleNamespace(kind="visitor", uid="v")) == []


async def test_a_list_not_answered_is_refused_never_guessed(mentions_host: StandInHost) -> None:
    async def lister(address: str, bearer: str) -> Any:
        raise mentionable.NotListed(503, "ai-agents did not say who may be mentioned.")

    mentionable.use_lister(lister)
    live = StandInSession(OWN, SESSION)
    with pytest.raises(mentionable.NotListed) as refused:
        await mentionable.mentionable_for(live, ADA)
    assert refused.value.status == 503
    await _relay(live, "@researcher hi")
    assert live.refusals() == [
        "The agents you mention were not run: ai-agents did not say who may be mentioned."
    ]
