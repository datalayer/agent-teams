# Copyright (c) 2025-2026 Datalayer, Inc.
#
# BSD 3-Clause License

"""Agent to agent in team mode: whether one agent may ask another, decided once.

In team mode an agent asks another by calling a team tool (`team_ask`,
`team_send`), never by writing its name. Agents that ask agents loop, and
spend, so the asking is bounded, and the bounds are held where an agent
cannot move them:

1. **A person starts every chain.** A chain is the turns that follow one
   message of a person. An agent that no chain asked asks nobody.
2. **At most `MAX_HOPS` hops** after the person's message, and **at most
   `MAX_CHAIN_TURNS` agent turns** a chain.
3. **Same account only.** An agent asks another only when both are run as
   the same account. For a native agent the account is its sponsor's.
4. **For the person who started it.** Every hop runs for that person
   (`Chain.person`): their limits and their approvals, under the policy of
   each agent's own account. Each agent's turn is paid by the account it is
   run as, as for a message a person sends it: a chain stays in one
   account, so one account pays it.
5. **The count cannot be reset.** The record of a message (`contract.Chain`)
   is written by the server (`Chain.asked_by`), never by an agent.
6. **A chain is stopped on purpose, by anybody who writes in the session**
   (`STOPPED`): the team tool `team_stop`, or the cancellation of its root
   task. A new message stops nothing: with several people writing, it would
   end chains by accident.

Session mode has no agent to agent at all: every agent reads every answer,
and the person names who continues.

`decide` is pure: it is given the chain's record, the two accounts, the
session's mode and what the server counted, reads nothing and awaits
nothing. A refusal is one sentence for the agent that asked (`Decision`).
"""

from __future__ import annotations

from typing import Any, Literal, Mapping, NamedTuple, Optional

from .contract import (
    MAX_CHAIN_TURNS,
    MAX_HOPS,
    SESSION_MODE,
    Chain,
    Mode,
    same_account,
)

__all__ = [
    "ALLOWED",
    "NO_AGENT_TO_AGENT",
    "NO_CHAIN",
    "OTHER_ACCOUNT",
    "STOPPED",
    "TOO_MANY_HOPS",
    "TOO_MANY_TURNS",
    "Decision",
    "Why",
    "decide",
    "refused",
    "turn_allowed",
]

#: Why an ask is refused, as a test and a log name it.
Why = Literal[
    "",
    "session_mode",
    "no_chain",
    "stopped",
    "other_account",
    "hops",
    "turns",
    "not_a_member",
    "first_member_away",
    "not_invited",
]

#: Said to an agent that asks another in a session in session mode.
NO_AGENT_TO_AGENT = (
    "This session is in session mode: an agent asks no other agent in it. Every "
    "member reads your answer, and a person names who continues."
)

#: Said to an agent that asks while no person's message asked it.
NO_CHAIN = (
    "You ask another agent only while you answer a message: a person starts every "
    "chain, and none is open for you now."
)

#: Said to an agent whose chain a person stopped.
STOPPED = (
    "This chain was stopped by a person who writes in the session: finish your "
    "answer, and ask nobody further."
)

#: Said to an agent that asks an agent run as another account.
OTHER_ACCOUNT = (
    "@{name} is run as another account than you: an agent asks only an agent run "
    "as its own account. A person may send it a message."
)

#: Said to an agent that asks past the hops of its chain.
TOO_MANY_HOPS = (
    "This chain reached its {most} hops: answer with what you have, and ask nobody further."
)

#: Said to an agent that asks past the turns of its chain.
TOO_MANY_TURNS = (
    "This chain reached its {most} agent turns: answer with what you have, and ask nobody further."
)


class Decision(NamedTuple):
    """Whether something a member asks is allowed, and the sentence that refuses it."""

    #: Whether it is allowed.
    allow: bool
    #: Why not, in one sentence for whoever asked; ``""`` when allowed.
    sentence: str = ""
    #: Why not, as a test and a log name it; ``""`` when allowed.
    why: Why = ""


#: What `decide` answers an ask that is allowed.
ALLOWED = Decision(True)


def refused(sentence: str, why: Why) -> Decision:
    """
    Say a refusal.

    Parameters
    ----------
    sentence : str
        Why, in one sentence for whoever asked.
    why : Why
        Why, as a test and a log name it.

    Returns
    -------
    Decision
        The refusal.
    """
    return Decision(False, sentence, why)


def turn_allowed(turns: int) -> Decision:
    """
    Say whether a chain has a turn left.

    Parameters
    ----------
    turns : int
        The agent turns the server counted on the chain so far.

    Returns
    -------
    Decision
        A refusal once `MAX_CHAIN_TURNS` turns ran.
    """
    if turns >= MAX_CHAIN_TURNS:
        return refused(TOO_MANY_TURNS.format(most=MAX_CHAIN_TURNS), "turns")
    return ALLOWED


def decide(
    chain: Optional[Chain],
    *,
    asker: Mapping[str, Any],
    asked: Mapping[str, Any],
    mode: Mode,
    turns: int,
    stopped: bool = False,
    name: str = "",
) -> Decision:
    """
    Decide whether an agent may ask another, in one sentence when it may not.

    Nothing is read: the server gives what it holds.

    Parameters
    ----------
    chain : Chain or None
        The record of the message the asking agent answers, as the server
        wrote it; ``None`` when no message of a chain is open for it.
    asker : RunsAs
        The account the asking agent is run as; its sponsor's for a native agent.
    asked : RunsAs
        The account the agent asked is run as.
    mode : Mode
        The session's mode.
    turns : int
        The agent turns the server counted on the chain so far.
    stopped : bool
        Whether a person stopped the chain.
    name : str
        How the agent asked is typed, for the sentence.

    Returns
    -------
    Decision
        `ALLOWED`, or the first refusal that holds: session mode, no chain,
        a chain stopped, another account, the hops, the turns.
    """
    if mode == SESSION_MODE:
        return refused(NO_AGENT_TO_AGENT, "session_mode")
    if chain is None:
        return refused(NO_CHAIN, "no_chain")
    if stopped:
        return refused(STOPPED, "stopped")
    if not same_account(asker, asked):
        return refused(
            OTHER_ACCOUNT.format(name=str(name).lstrip("@") or "that agent"), "other_account"
        )
    if chain.hop >= MAX_HOPS:
        return refused(TOO_MANY_HOPS.format(most=MAX_HOPS), "hops")
    return turn_allowed(turns)
