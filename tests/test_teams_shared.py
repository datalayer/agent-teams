# Copyright (c) 2025-2026 Datalayer, Inc.
#
# BSD 3-Clause License

"""Session mode: what a turn holds, who may be a member, who answers, what is
read, and the one shared summary. And the invite that lets a native agent in."""

from __future__ import annotations

from typing import Any, Optional, Sequence

import pytest
from pydantic import ValidationError

from agent_teams.mentions.contract import (
    MAX_MENTIONS,
    MAX_POST_CHARS,
    SHARED_CONTEXT_TOKENS,
    SHARED_RECENT_MESSAGES,
)
from agent_teams.mentions.shared import (
    FIRST_MEMBER_AWAY,
    INVITE_ENDED,
    NOT_INVITED,
    SPONSOR_WRITES_NO_MORE,
    Summary,
    ToolLine,
    Turn,
    admitted,
    agent_turn,
    approx_tokens,
    fold,
    may_join,
    person_turn,
    read_from,
    summary_due,
    to_fold,
    turn_order,
)
from agent_teams.mentions.store import MemoryStore

S = "01JAAAAAAAAAAAAAAAAAAAAAAA:01JBBBBBBBBBBBBBBBBBBBBBBB"
A = "01JAGENTA00000000000000000"
ADA = {"kind": "user", "handle": "ada"}
ACME = {"kind": "organization", "handle": "acme"}
ANN = {"kind": "person", "uid": "ann", "name": "Ann", "handle": "ann"}
BOT = {"kind": "agent", "uid": A, "name": "Researcher", "runs_as": ADA}
NOW = 1_800_000_000.0


# --- a turn -----------------------------------------------------------------------------------


def test_a_turn_holds_a_message_an_answer_and_one_line_per_tool() -> None:
    said = person_turn(ANN, "Find the paper.", "m1")
    assert (said.author["kind"], said.tools, said.reply_to) == ("person", (), "")
    answer = agent_turn(
        BOT,
        "Found it.",
        [ToolLine(tool="search", outcome="done"), ToolLine(tool="fs/read", outcome="failed")],
        "m2",
        "m1",
    )
    assert [line.said() for line in answer.tools] == ["search (done)", "fs/read (failed)"]
    assert answer.reply_to == "m1" and answer.tokens > approx_tokens("Found it.")


def test_a_tool_line_never_holds_an_input_or_an_output() -> None:
    """A line is the tool and its outcome: no other field, no free text."""
    for extra in ("input", "output", "args", "result", "arguments"):
        with pytest.raises(ValidationError):
            ToolLine(tool="search", outcome="done", **{extra: "secret"})
    # An outcome is one of three words, and a tool's name holds no space: nothing rides in either.
    with pytest.raises(ValidationError):
        ToolLine(tool="search", outcome="found the password hunter2")  # type: ignore[arg-type]
    with pytest.raises(ValidationError):
        ToolLine(tool="search q=the password", outcome="done")
    with pytest.raises(ValidationError):
        ToolLine(tool="x" * 129, outcome="done")


def test_a_turn_never_holds_reasoning_files_or_memory() -> None:
    for extra in ("reasoning", "thinking", "files", "memory", "tool_calls"):
        with pytest.raises(ValidationError):
            Turn(message_id="m1", author=dict(BOT), text="Done.", **{extra: "x"})
    with pytest.raises(ValidationError):
        person_turn(ANN, "x" * (MAX_POST_CHARS + 1), "m1")
    # Only an agent's turn says tools.
    with pytest.raises(ValidationError):
        Turn(
            message_id="m1",
            author=dict(ANN),
            text="Hi",
            tools=(ToolLine(tool="t", outcome="done"),),
        )


# --- members ----------------------------------------------------------------------------------


def test_an_agent_run_as_the_session_s_account_is_a_member() -> None:
    assert may_join(ADA, {"kind": "user", "handle": "Ada"}).allow


def test_an_agent_of_another_account_is_never_a_member_and_is_told_team_mode() -> None:
    decided = may_join(ADA, ACME, name="@analyst")
    assert (decided.allow, decided.why) == (False, "not_a_member")
    assert "@analyst" in decided.sentence and "team mode" in decided.sentence
    assert "ada" in decided.sentence


def test_an_invited_native_agent_of_a_writer_is_a_member() -> None:
    assert may_join(ACME, {"kind": "user", "handle": "ann"}, invited=True).allow
    assert not may_join(ACME, {"kind": "user", "handle": "ann"}).allow


# --- the invite -------------------------------------------------------------------------------


def _invite(**changes: Any) -> dict[str, Any]:
    invite = {
        "uid": "i1",
        "session": S,
        "sponsor": {"uid": "ann", "name": "Ann"},
        "client": "claude-code",
        "agent_uid": A,
        "approved": True,
        "key": {},
        "mode": "session",
        "invited_by_uid": "ada",
        "expires": "2027-06-01T00:00:00Z",
        "revoked": False,
        "ended": False,
    }
    invite.update(changes)
    return invite


def _admitted(invite: Optional[dict[str, Any]], **changes: Any) -> Any:
    asked = {
        "session": S,
        "sponsor_uid": "ann",
        "client": "claude-code",
        "now": NOW,
        "sponsor_writes": True,
    }
    asked.update(changes)
    return admitted(invite, **asked)


def test_an_invite_lets_a_native_agent_in() -> None:
    assert _admitted(_invite()).allow
    assert _admitted(_invite(session=S.lower())).allow


def test_the_sponsor_s_own_sign_in_stands_for_the_approval_of_a_key() -> None:
    waiting = _invite(approved=False)
    assert _admitted(waiting, signed_in=True).allow
    # Anybody else with that invite is refused until its key is approved.
    assert _admitted(waiting).sentence == NOT_INVITED.format(client="claude-code")


def test_a_sign_in_lets_in_by_that_very_invite_and_no_other() -> None:
    other = "01JAAAAAAAAAAAAAAAAAAAAAAA:01JCCCCCCCCCCCCCCCCCCCCCCC"
    for invite, asked in (
        (None, {}),
        (_invite(approved=False, session=other), {}),
        (_invite(approved=False, sponsor={"uid": "bob", "name": "Bob"}), {}),
        (_invite(approved=False, client="codex"), {}),
        (_invite(approved=False, revoked=True), {}),
        (_invite(approved=False, ended=True), {}),
        (_invite(approved=False, expires="2026-01-01T00:00:00Z"), {}),
        (_invite(approved=False), {"sponsor_writes": False}),
    ):
        decided = _admitted(invite, signed_in=True, **asked)
        assert (decided.allow, decided.why) == (False, "not_invited")


def test_a_sign_in_alone_never_lets_an_agent_in() -> None:
    decided = _admitted(None)
    assert (decided.allow, decided.why) == (False, "not_invited")
    assert decided.sentence == NOT_INVITED.format(client="claude-code")
    assert "ask whoever may share" in decided.sentence and "\n" not in decided.sentence


def test_an_invite_is_for_one_session_one_sponsor_and_one_client() -> None:
    other = "01JAAAAAAAAAAAAAAAAAAAAAAA:01JCCCCCCCCCCCCCCCCCCCCCCC"
    for invite in (
        _invite(session=other),
        _invite(sponsor={"uid": "bob", "name": "Bob"}),
        _invite(client="codex"),
        _invite(approved=False),
    ):
        assert _admitted(invite).sentence == NOT_INVITED.format(client="claude-code")
    assert not _admitted(_invite(), client="cursor").allow


def test_a_revoked_ended_or_expired_invite_never_lets_in() -> None:
    for invite in (
        _invite(revoked=True),
        _invite(ended=True),
        _invite(expires="2026-01-01T00:00:00Z"),
        _invite(expires="not a date"),
        _invite(expires=""),
    ):
        decided = _admitted(invite)
        assert (decided.allow, decided.sentence) == (False, INVITE_ENDED)


def test_an_invite_never_outlives_its_sponsor_s_right_to_write() -> None:
    decided = _admitted(_invite(), sponsor_writes=False)
    assert (decided.allow, decided.sentence) == (False, SPONSOR_WRITES_NO_MORE)


# --- the order --------------------------------------------------------------------------------


def test_the_agents_named_run_in_the_order_named_each_once() -> None:
    assert turn_order(["b", "a", "b", "c"], "first", first_running=True).members == ("b", "a", "c")
    assert len(turn_order(list("abcde"), None, first_running=False).members) == MAX_MENTIONS


def test_a_message_that_names_nobody_is_the_first_member_s() -> None:
    assert turn_order([], "first", first_running=True) == (("first",), "")


def test_nobody_is_run_when_the_first_member_is_not_running() -> None:
    """The person is told to name one: no agent is started by a message."""
    for first in ("first", None):
        order = turn_order([], first, first_running=False)
        assert order.members == () and order.sentence == FIRST_MEMBER_AWAY
    assert "name the agent" in FIRST_MEMBER_AWAY


# --- the read and the summary -----------------------------------------------------------------


def test_a_member_reads_from_its_last_turn_and_the_whole_the_first_time() -> None:
    assert read_from(0, None) == (0, False)
    assert read_from(7, None) == (7, False)


def test_a_member_behind_the_summary_reads_it_then_the_recent_messages() -> None:
    summary = Summary(upto=40, text="Before: …", tokens=3)
    assert read_from(0, summary) == (40, True)
    assert read_from(39, summary) == (40, True)
    # Its last turn is after what the summary covers: it has read that past itself.
    assert read_from(40, summary) == (40, False)
    assert read_from(55, summary) == (55, False)


def test_a_summary_is_due_past_the_bound_only() -> None:
    assert not summary_due(SHARED_CONTEXT_TOKENS)
    assert summary_due(SHARED_CONTEXT_TOKENS + 1)


def test_the_recent_messages_are_never_folded() -> None:
    tail = [person_turn(ANN, f"message {n}", f"m{n}") for n in range(SHARED_RECENT_MESSAGES + 5)]
    assert to_fold(tail) == tail[:5]
    assert to_fold(tail[:SHARED_RECENT_MESSAGES]) == []


async def _filled(store: MemoryStore, turns: int) -> int:
    tail = 0
    for n in range(turns):
        tail = (await store.append_turn(S, person_turn(ANN, "x" * 4000, f"m{n}"))).tail_tokens
    return tail


async def test_the_summary_is_written_once_and_every_member_reads_the_same() -> None:
    store = MemoryStore()
    tail = await _filled(store, 40)
    assert summary_due(tail)
    calls: list[int] = []

    async def summarise(address: str, held: Optional[Summary], turns: Sequence[Turn]) -> str:
        calls.append(len(turns))
        return f"{len(turns)} messages about x."

    written = await fold(store, S, summarise)
    assert written is not None and written.upto == 40 - SHARED_RECENT_MESSAGES
    assert await store.summary(S) == written
    # What is left after it is the recent messages, in full, and under the bound.
    after = await store.turns_after(S, written.upto, 500)
    assert [turn.seq for turn in after] == list(range(21, 41))
    assert not summary_due((await store.append_turn(S, person_turn(ANN, "hi", "m99"))).tail_tokens)
    # Nothing new to take in: no second summary is paid for.
    assert await fold(store, S, summarise) is None
    assert calls == [20]


async def test_two_folds_at_once_write_one_summary() -> None:
    store = MemoryStore()
    await _filled(store, 40)

    async def summarise(address: str, held: Optional[Summary], turns: Sequence[Turn]) -> str:
        # Another fold writes while this one is at its model.
        await store.set_summary(
            S, Summary(upto=turns[-1].seq, text="first", tokens=2), was=0, folded_tokens=0
        )
        return "second"

    assert await fold(store, S, summarise) is None
    held = await store.summary(S)
    assert held is not None and held.text == "first"


async def test_a_cursor_moves_when_its_member_writes_never_when_it_reads() -> None:
    store = MemoryStore()
    await store.append_turn(S, person_turn(ANN, "Hi", "m1"))
    assert await store.cursor(S, A) == 0
    await store.turns_after(S, 0, 10)
    assert await store.cursor(S, A) == 0
    placed = await store.append_turn(S, agent_turn(BOT, "Hello.", [], "m2", "m1"))
    assert placed.turn.seq == 2 and await store.cursor(S, A) == 2
