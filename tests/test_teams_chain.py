# Copyright (c) 2025-2026 Datalayer, Inc.
#
# BSD 3-Clause License

"""Agent to agent in team mode: each bound of a chain, and the sentence that refuses."""

from __future__ import annotations

from agent_teams.mentions.chain import (
    ALLOWED,
    NO_AGENT_TO_AGENT,
    NO_CHAIN,
    OTHER_ACCOUNT,
    STOPPED,
    TOO_MANY_HOPS,
    TOO_MANY_TURNS,
    decide,
    turn_allowed,
)
from agent_teams.mentions.contract import MAX_CHAIN_TURNS, MAX_HOPS, Chain

A = "01JAGENTA00000000000000000"
ADA = {"kind": "user", "handle": "ada"}
BOB = {"kind": "user", "handle": "bob"}
ORG = {"kind": "organization", "handle": "acme"}


def _chain(hop: int = 0) -> Chain:
    chain = Chain.started("m1", "ann")
    for _ in range(hop):
        chain = chain.asked_by(A)
    return chain


def test_an_agent_of_a_chain_asks_an_agent_of_its_own_account() -> None:
    assert decide(_chain(), asker=ADA, asked=ADA, mode="team", turns=1) == ALLOWED
    assert decide(_chain(MAX_HOPS - 1), asker=ORG, asked=ORG, mode="team", turns=7).allow


def test_an_agent_never_asks_an_agent_in_session_mode() -> None:
    decided = decide(_chain(), asker=ADA, asked=ADA, mode="session", turns=0)
    assert (decided.allow, decided.sentence, decided.why) == (
        False,
        NO_AGENT_TO_AGENT,
        "session_mode",
    )


def test_an_agent_never_asks_when_no_person_started_a_chain() -> None:
    decided = decide(None, asker=ADA, asked=ADA, mode="team", turns=0)
    assert (decided.allow, decided.sentence, decided.why) == (False, NO_CHAIN, "no_chain")


def test_an_agent_never_asks_an_agent_of_another_account() -> None:
    for other in (BOB, ORG, {"kind": "organization", "handle": "ada"}):
        decided = decide(_chain(), asker=ADA, asked=other, mode="team", turns=0, name="@researcher")
        assert not decided.allow and decided.why == "other_account"
        assert decided.sentence == OTHER_ACCOUNT.format(name="researcher")


def test_a_chain_never_goes_past_three_hops() -> None:
    assert decide(_chain(MAX_HOPS - 1), asker=ADA, asked=ADA, mode="team", turns=3).allow
    decided = decide(_chain(MAX_HOPS), asker=ADA, asked=ADA, mode="team", turns=3)
    assert (decided.allow, decided.why) == (False, "hops")
    assert decided.sentence == TOO_MANY_HOPS.format(most=3)


def test_a_chain_never_runs_more_than_eight_agent_turns() -> None:
    assert decide(_chain(), asker=ADA, asked=ADA, mode="team", turns=MAX_CHAIN_TURNS - 1).allow
    decided = decide(_chain(), asker=ADA, asked=ADA, mode="team", turns=MAX_CHAIN_TURNS)
    assert (decided.allow, decided.why) == (False, "turns")
    assert decided.sentence == TOO_MANY_TURNS.format(most=8)
    assert turn_allowed(MAX_CHAIN_TURNS - 1).allow and not turn_allowed(MAX_CHAIN_TURNS + 3).allow


def test_a_stopped_chain_never_asks_again() -> None:
    decided = decide(_chain(), asker=ADA, asked=ADA, mode="team", turns=1, stopped=True)
    assert (decided.allow, decided.sentence, decided.why) == (False, STOPPED, "stopped")


def test_every_refusal_is_one_sentence_for_the_sender() -> None:
    for sentence in (
        NO_AGENT_TO_AGENT,
        NO_CHAIN,
        STOPPED,
        OTHER_ACCOUNT.format(name="x"),
        TOO_MANY_HOPS.format(most=3),
        TOO_MANY_TURNS.format(most=8),
    ):
        assert sentence.endswith(".") and "\n" not in sentence and len(sentence) < 260
