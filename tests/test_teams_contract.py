# Copyright (c) 2025-2026 Datalayer, Inc.
#
# BSD 3-Clause License

"""The contract of agent teams: the modes, the chain's record, the tools, and
the TypeScript module that says the same values."""

from __future__ import annotations

import re
from pathlib import Path
from typing import get_args

import pytest
from pydantic import ValidationError

from agent_teams.mentions import contract
from agent_teams.mentions.contract import (
    BOARD_TOOLS,
    CLAIM_LEASE_S,
    DEFAULT_MODE,
    EVENT_TYPES,
    ITEM_STATES,
    MAX_CHAIN_TURNS,
    MAX_HOPS,
    MEMBER_STATUSES,
    MENTION_DEADLINE_S,
    MODES,
    OUTCOMES,
    REQUEST_STATES,
    SCOPE_MESSAGE,
    SCOPE_READ,
    SHARED_CONTEXT_TOKENS,
    TASK_CAPABLE,
    TASK_LIFETIME_S,
    TASK_STATES,
    TEAM_TOOLS,
    TEAM_WAIT_SECONDS,
    Chain,
    mode_of,
    same_account,
    tool_named,
)
from agent_teams.mentions.store import TeamEvent

AGENT = "01JAGENT000000000000000000"
TS = Path(__file__).resolve().parents[1] / "src" / "teamContract.ts"


def test_a_session_is_in_team_mode_unless_session_mode_is_said() -> None:
    assert MODES == ("team", "session") and DEFAULT_MODE == "team"
    assert mode_of(None) == "team" and mode_of("team") == "team"
    assert mode_of("session") == "session"


def test_no_other_word_names_a_mode() -> None:
    for bad in ("", "shared", "Team", 0, "separated"):
        with pytest.raises(ValueError, match="one of team, session"):
            mode_of(bad)


def test_the_bounds_are_the_decided_ones() -> None:
    assert (MAX_HOPS, MAX_CHAIN_TURNS) == (3, 8)
    assert (TEAM_WAIT_SECONDS, TASK_LIFETIME_S) == (50, 3600)
    assert SHARED_CONTEXT_TOKENS > 0
    # A claim outlives the time an agent has to answer; a task bounds a chain of turns.
    assert MENTION_DEADLINE_S < CLAIM_LEASE_S < TASK_LIFETIME_S


def test_the_tools_their_scopes_and_the_long_ones() -> None:
    assert [tool.name for tool in TEAM_TOOLS] == [
        "team_join",
        "team_leave",
        "team_members",
        "team_read",
        "team_status",
        "team_wait",
        "team_ask",
        "team_send",
        "team_request_status",
        "team_reply",
        "team_wake",
        "team_stop",
    ]
    assert [tool.name for tool in BOARD_TOOLS] == [
        "team_board_list",
        "team_board_add",
        "team_board_take",
        "team_board_update",
        "team_board_finish",
    ]
    assert tool_named("team_board_take") is BOARD_TOOLS[2]
    assert (SCOPE_READ, SCOPE_MESSAGE) == ("teams:read", "teams:message")
    assert {tool.name for tool in TEAM_TOOLS if tool.scope == SCOPE_MESSAGE} == {
        "team_join",
        "team_leave",
        "team_ask",
        "team_send",
        "team_reply",
        "team_wake",
        "team_stop",
    }
    assert TASK_CAPABLE == ("team_wait", "team_ask")
    assert tool_named("team_ask").task_capable and not tool_named("team_send").task_capable
    assert all(tool.description for tool in TEAM_TOOLS)
    with pytest.raises(KeyError):
        tool_named("team_delegate")


def test_the_events_and_the_states() -> None:
    assert EVENT_TYPES == (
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
    )
    assert ITEM_STATES == ("blocked", "ready", "in_progress", "done")
    assert OUTCOMES == ("done", "released", "cancelled")
    # Every event the store publishes is one of them.
    assert set(get_args(TeamEvent.model_fields["type"].annotation)) == set(EVENT_TYPES)


def test_the_bounds_of_a_turn_a_wake_up_and_the_board() -> None:
    assert (contract.TURN_ENDING_S, contract.EVENT_POLL_S, contract.EVENT_LOG_ROWS) == (
        100,
        5,
        1000,
    )
    assert (
        contract.WAKE_PENDING,
        contract.WAKE_SESSION_PENDING,
        contract.WAKE_EVERY_S,
        contract.WAKE_REPEAT_DAYS,
    ) == (10, 20, 300, 7)
    assert (
        contract.BOARD_LEASE_S,
        contract.BOARD_LEASE_ENDING_S,
        contract.BOARD_OPEN_ITEMS,
        contract.BOARD_DONE_DAYS,
        contract.BOARD_LABELS,
        contract.BOARD_ROWS,
    ) == (1800, 300, 200, 30, 10, 50)
    assert REQUEST_STATES == ("delivered", "read", "answered", "refused")
    assert MEMBER_STATUSES == ("working", "idle", "blocked")
    assert TASK_STATES == ("working", "input_required", "completed", "failed", "cancelled")


def test_a_chain_starts_at_a_person_and_goes_one_hop_at_a_time() -> None:
    chain = Chain.started("m1", "ann")
    assert (chain.root, chain.hop, chain.asker, chain.person) == ("m1", 0, "", "ann")
    hop = chain.asked_by(AGENT.lower())
    assert (hop.root, hop.hop, hop.asker, hop.person) == ("m1", 1, AGENT, "ann")


def test_no_record_says_a_fourth_hop() -> None:
    """The record never says more than `MAX_HOPS`: the count cannot be passed."""
    chain = Chain.started("m1", "ann")
    for _ in range(MAX_HOPS):
        chain = chain.asked_by(AGENT)
    assert chain.hop == MAX_HOPS
    with pytest.raises(ValidationError):
        chain.asked_by(AGENT)
    with pytest.raises(ValidationError):
        Chain(root="m1", hop=MAX_HOPS + 1, asker=AGENT, person="ann")


def test_a_chain_is_never_without_the_person_it_runs_for() -> None:
    with pytest.raises(ValidationError):
        Chain(root="m1", person="")
    # A person asks at hop 0, an agent at every hop after it.
    with pytest.raises(ValidationError):
        Chain(root="m1", hop=1, person="ann")
    with pytest.raises(ValidationError):
        Chain(root="m1", hop=0, asker=AGENT, person="ann")
    with pytest.raises(ValidationError):
        Chain(root="not a message id", person="ann")


def test_a_chain_s_record_is_never_changed() -> None:
    chain = Chain.started("m1", "ann")
    with pytest.raises(ValidationError):
        chain.hop = 0  # type: ignore[misc]
    with pytest.raises(ValidationError):
        Chain(root="m1", person="ann", turns=0)  # type: ignore[call-arg]


def test_the_same_account_is_the_same_kind_and_handle() -> None:
    ada = {"kind": "user", "handle": "ada"}
    assert same_account(ada, {"kind": "user", "handle": "ADA "})
    assert not same_account(ada, {"kind": "organization", "handle": "ada"})
    assert not same_account(ada, {"kind": "user", "handle": "bob"})
    # An account with no handle is the same as none.
    assert not same_account({"kind": "user", "handle": ""}, {"kind": "user", "handle": ""})


# --- TypeScript says the same ---------------------------------------------------------------


def _ts_constants() -> dict[str, object]:
    """The ``export const`` values of the TypeScript module that are a number or a string."""
    found: dict[str, object] = {}
    for name, value in re.findall(
        r"^export const (\w+)(?:: [\w\[\] ]+)? = ('[^']*'|\d+);$", TS.read_text(), re.M
    ):
        found[name] = int(value) if value.isdigit() else value.strip("'")
    return found


def _ts_list(name: str) -> tuple[str, ...]:
    """The strings of an ``export const NAME = [...]`` of the TypeScript module."""
    body = re.search(rf"export const {name}[^=]*= \[(.*?)\];", TS.read_text(), re.S)
    assert body, name
    return tuple(re.findall(r"'([^']+)'", body.group(1)))


def test_typescript_says_every_number_and_name_python_says() -> None:
    said = _ts_constants()
    assert len(said) >= 28, sorted(said)
    for name, value in said.items():
        assert getattr(contract, name) == value, name
    for name in (
        "MAX_HOPS",
        "MAX_CHAIN_TURNS",
        "SHARED_CONTEXT_TOKENS",
        "TEAM_WAIT_SECONDS",
        "TASK_LIFETIME_S",
        "SCOPE_READ",
        "SCOPE_MESSAGE",
        "EVENT_MESSAGE",
        "EVENT_MEMBER_STATUS",
        "TEAM_JOIN",
        "TEAM_STOP",
        "TEAM_WAKE",
        "EVENT_WAKE",
        "EVENT_TURN_ENDING",
        "EVENT_ITEM_READY",
        "EVENT_POLL_S",
        "TURN_ENDING_S",
        "WAKE_PENDING",
        "WAKE_SESSION_PENDING",
        "WAKE_EVERY_S",
        "WAKE_REPEAT_DAYS",
        "BOARD_LEASE_S",
        "BOARD_LEASE_ENDING_S",
        "BOARD_OPEN_ITEMS",
        "BOARD_DONE_DAYS",
        "BOARD_ROWS",
        "BOARD_FINISH",
    ):
        assert name in said, name


def test_typescript_says_the_same_lists_and_tools() -> None:
    for name in (
        "MODES",
        "REQUEST_STATES",
        "MEMBER_STATUSES",
        "TASK_STATES",
        "CLIENTS",
        "ITEM_STATES",
        "OUTCOMES",
    ):
        assert _ts_list(name) == getattr(contract, name), name
    events = re.search(r"export const EVENT_TYPES[^=]*= \[(.*?)\];", TS.read_text(), re.S)
    assert events is not None
    assert tuple(getattr(contract, name) for name in re.findall(r"\w+", events.group(1))) == (
        EVENT_TYPES
    )
    tools = re.findall(
        r"\{ name: (\w+), scope: '([^']+)', taskCapable: (true|false) \}", TS.read_text()
    )
    assert [(getattr(contract, name), scope, long == "true") for name, scope, long in tools] == [
        (tool.name, tool.scope, tool.task_capable) for tool in TEAM_TOOLS + BOARD_TOOLS
    ]


# --- the pages say the same -----------------------------------------------------------------

DOCS = TS.parents[1] / "docs" / "docs" / "sessions"


def test_the_pages_say_every_tool_and_every_bound() -> None:
    tools_page = (DOCS / "team-tools.mdx").read_text(encoding="utf-8")
    modes_page = (DOCS / "team-and-session-modes.mdx").read_text(encoding="utf-8")
    for tool in TEAM_TOOLS:
        assert f"| `{tool.name}` |" in tools_page, tool.name
        assert f"| `{tool.scope}` |" in tools_page
    board_page = (DOCS / "the-board.mdx").read_text(encoding="utf-8")
    for tool in BOARD_TOOLS:
        assert f"| `{tool.name}` |" in board_page, tool.name
    for event in EVENT_TYPES:
        assert f"`{event}`" in tools_page, event
    for name in (
        "MAX_HOPS",
        "MAX_CHAIN_TURNS",
        "PERSON_MESSAGES_PER_MINUTE",
        "TEAM_WAIT_SECONDS",
        "TASK_LIFETIME_S",
        "CLAIM_LEASE_S",
        "SHARED_CONTEXT_TOKENS",
        "SHARED_RECENT_MESSAGES",
        "SHARED_READ_ROWS",
        "TURN_ENDING_S",
        "EVENT_LOG_ROWS",
        "EVENT_POLL_S",
        "WAKE_PENDING",
        "WAKE_SESSION_PENDING",
        "WAKE_EVERY_S",
        "WAKE_REPEAT_DAYS",
        "BOARD_LEASE_S",
        "BOARD_LEASE_ENDING_S",
        "BOARD_OPEN_ITEMS",
        "BOARD_DONE_DAYS",
        "BOARD_LABELS",
        "BOARD_BLOCKED_BY",
        "BOARD_ROWS",
    ):
        assert f"| `{name}` | {getattr(contract, name)} |" in modes_page, name
    for page in (tools_page, modes_page, board_page):
        low = page.lower()
        assert "nexus" not in low and "coding agent" not in low
