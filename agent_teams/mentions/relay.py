# Copyright (c) 2025-2026 Datalayer, Inc.
#
# BSD 3-Clause License

"""A person's mention of an agent, relayed by ai-agents, its answer posted where it was named.

A person writes ``@researcher …`` in session S (of another agent). The agents
the message names answer it; S's own agent answers when it names nobody, or
names S's own agent (alone or with others). Before S's own agent is run,
`addressed` says whether the message is for other agents alone: then S's own
agent is not run at all (no model call), the message is kept in S and the
agents named run. A text that names nobody, or that names S's own agent, is
answered from the text alone; any other reads who may be named, once, and
hands the list on to the relay.

What S's own agent is typed as is said with the answer (`Addressed.own`) and
held on S from the first message that names somebody (`own_names`), from
what was read anyway: the host tells it to the own agent's model as an
instruction of its turn (`envelope.own_agent_told`), so that it knows a
message naming it is its own to answer. A session nobody was named in holds
none, and its agent is told nothing.

As the message is accepted, `relay_mentions` schedules one task beside it —
never holding up the poster's stream, and costing nothing when the text names
nobody:

- the agents the poster may mention are read once (`MentionableFor`: ai-agents'
  list, and the agents attached to S), and the names matched against
  them (`names.mentions_of`);
- every agent of a runtime named is handed to ai-agents in **one** call for the
  message, as the poster (``POST /api/ai-agents/v1/agents/sessions/{address}/mentions``):
  ai-agents is the one place that knows every deployment, who may open it and
  the account it runs as. It checks the poster may open each, runs each once
  per (S, message, agent) in a session of its own for the poster (billed to
  the account the agent runs as), tells it the mention quoted under its
  provenance header with S's messages only for an agent of the same account,
  hands it to that agent's runtime with a mention token it signs for that one
  mention (`a2a.mention_call`: the poster's token goes to ai-agents and no
  further), and streams back what happens (`working`, `answered`, `refused`, `known`);
- each answer, once S's own turn is over, is posted into S as a message
  stamped with an `AgentAuthor` (the host's `posting_as`), kept quoted in
  S's store and told to everybody connected (`LiveSession.tell_said`). Each is
  posted in a task of its own while the stream is read on: one agent's answer
  waiting for S's turn never holds back another's working line or answer;
  the posts of a session go one at a time (`posting_lock`);
- everybody in S sees it working meanwhile (`TellWorking`);
- an attached agent (``reach: attached``) stays on this runtime: it is told
  the mention on S's ui socket, on its own connections alone
  (`DeliverAttached`, `ONLY_FOR`), never with S's messages
  (it reads the session itself), and posts its answer itself.

Only a person's message relays (the host's `runs_mentions`), and never
in a session a mention opened (its ``runs_on`` is ``{kind: session}``): an
agent's answer runs no agent: a name in an answer is text, and an agent asks
another by calling the team tool `team_ask` (`mentions.tools`), within the
bounds of a chain (`mentions.chain`). What is refused is
told in one sentence to the poster alone, on S's ui socket (`ONLY_FOR`).
"""

from __future__ import annotations

import asyncio
import json
import logging
from datetime import datetime, timedelta, timezone
from typing import Any, AsyncIterator, Dict, Iterable, List, NamedTuple, Optional, Set, Tuple

from .contract import (
    CONTEXT_MESSAGES,
    MAX_MENTIONS,
    MAX_POST_CHARS,
    MENTION_DEADLINE_S,
    ONLY_FOR,
    RELAYED,
    TURN_KEY,
    AgentAuthor,
    AgentPost,
    AgentWorking,
    AttachedMention,
    Mentionable,
    agent_author,
    reader_key,
    turn_key,
)
from .envelope import quoted_for_model, quoted_post
from .host import host
from .names import mention_key, mentions_of, named_in
from .safeguards import not_attached

__all__ = [
    "Addressed",
    "OWN_AGENT",
    "Refused",
    "addressed",
    "answered",
    "forget",
    "own_names",
    "posting_lock",
    "reason_of",
    "relay_mentions",
    "tell_refused",
    "tell_working",
    "turns_over",
    "use",
]

logger = logging.getLogger(__name__)

#: The longest the answers wait for the turn their mention was part of, in seconds.
_TURN_WAIT_S = 600.0

#: What the relay calls, set by `use` (tests, and the attached backbone).
_HOOKS: Dict[str, Any] = {}

#: The relay tasks running: held so none is collected before it ends.
_TASKS: Set["asyncio.Task[None]"] = set()

#: ``(session address, body, bearer) -> AsyncIterator[event]``: ai-agents' relay.
HandOff = Any

#: The attribute of a held session holding its posting lock (`posting_lock`).
_POSTING = "_mentions_posting"


def posting_lock(live: Any) -> asyncio.Lock:
    """
    Say the lock a post into a session holds while it is kept and told.

    A post reads the ids said before it, keeps the message, saves, then tells
    what is new: two posts at once would each tell the other's message as
    theirs. Relayed answers and attached agents' posts hold it.

    Parameters
    ----------
    live : LiveSession
        The session.

    Returns
    -------
    asyncio.Lock
        Its lock, made at its first post and gone with the session.
    """
    lock = getattr(live, _POSTING, None)
    if lock is None:
        lock = asyncio.Lock()
        setattr(live, _POSTING, lock)
    return lock


def use(**hooks: Any) -> None:
    """
    Say what the relay calls in place of its defaults.

    Parameters
    ----------
    **hooks : Any
        ``mentionable_for`` (`MentionableFor`), ``tell_working``
        (`TellWorking`), ``deliver_attached`` (`DeliverAttached`),
        ``hand_off`` (``(address, body, bearer) -> AsyncIterator[dict]``:
        ai-agents' events); ``None`` takes one back.
    """
    known = {
        "mentionable_for",
        "invited_for",
        "tell_working",
        "deliver_attached",
        "hand_off",
    }
    for name, hook in hooks.items():
        if name not in known:
            raise TypeError(f"The relay calls no {name!r}.")
        if hook is None:
            _HOOKS.pop(name, None)
        else:
            _HOOKS[name] = hook


def forget() -> None:
    """Forget the hooks (a test)."""
    _HOOKS.clear()


def _mentionable_for() -> Any:
    """`MentionableFor`: the one `use` said, else `mentions.mentionable`'s."""
    hook = _HOOKS.get("mentionable_for")
    if hook is not None:
        return hook
    from .mentionable import mentionable_for

    return mentionable_for


def _invited_for() -> Any:
    """Who is invited into S and away (`mentionable.invited_for`), or the test's stand-in."""
    hook = _HOOKS.get("invited_for")
    if hook is not None:
        return hook
    if "mentionable_for" in _HOOKS:
        # Who may be named stands in: ai-agents' answer was not read, nobody is invited.
        async def nobody(live: Any, caller: Any) -> List[Mentionable]:
            return []

        return nobody
    from .mentionable import invited_for

    return invited_for


def tell_working(live: Any, working: Optional[AgentWorking], *, uid: str = "") -> None:
    """`TellWorking`, never failing the mention it tells of."""
    try:
        hook = _HOOKS.get("tell_working")
        if hook is None:
            hook = host().tell_working
        hook(live, working, uid=uid)
    except Exception as error:  # noqa: BLE001 - presence never fails a mention
        logger.warning("Session %s: an agent at work was not told: %s", live.uid, error)


class Addressed(NamedTuple):
    """Who a person's message is for in S, and what was read to say so."""

    #: Whether it names other agents alone: S's own agent is then not run.
    elsewhere: bool
    #: Who the poster may mention, when it was read; ``None`` when it was not.
    known: Optional[List[Mentionable]] = None
    #: Who is invited into S and away, read with ``known``.
    invited: Optional[List[Mentionable]] = None
    #: Why who may be mentioned was not read, when the read failed.
    failed: Optional[BaseException] = None
    #: What S's own agent is typed as (`own_names`); empty in a session
    #: nobody was named in.
    own: Tuple[str, ...] = ()


#: A message S's own agent answers, nothing read.
OWN_AGENT = Addressed(False)

#: The attribute of a held session holding what its own agent is typed as (`own_names`).
_OWN = "_mentions_own"


def own_names(live: Any) -> Tuple[str, ...]:
    """
    Say what a session's own agent is typed as, as far as its messages told.

    Held on the session from its first message that names somebody
    (`addressed`), in memory: nothing is read.

    Parameters
    ----------
    live : LiveSession
        The session.

    Returns
    -------
    tuple of str
        The names, compared form (`names.mention_key`), those ai-agents says
        first; empty in a session nobody was named in.
    """
    return tuple(getattr(live, _OWN, ()))


def _typed_as(live: Any, own: Iterable[str], listed: Iterable[str] = ()) -> Tuple[str, ...]:
    """Hold on S what its own agent is typed as, and say it: the names
    ai-agents says (``listed``) first, then those held, then its id and name.
    """
    typed: List[str] = []
    for name in (*sorted(listed), *own_names(live), *sorted(own)):
        # Only what can be typed: a name with a space in it names nobody.
        if name not in typed and named_in(f"@{name}") == [name]:
            typed.append(name)
    setattr(live, _OWN, tuple(typed))
    return tuple(typed)


def _own_listed_for() -> Any:
    """What ai-agents types S's own agent as (`mentionable.own_listed_for`), or the test's nobody."""
    if "mentionable_for" in _HOOKS:
        # Who may be named stands in: ai-agents' answer was not read.
        async def nothing(live: Any, caller: Any) -> Set[str]:
            return set()

        return nothing
    from .mentionable import own_listed_for

    return own_listed_for


async def addressed(live: Any, text: str, caller: Any) -> Addressed:
    """
    Say whether a person's message in a held session is for other agents alone.

    S's own agent answers (``elsewhere`` false) a message that names nobody,
    that names S's own agent, alone or with others, that only says a plain
    ``@word`` no agent is typed as, alone or beside other agents (it may be
    its own name, not read), that anybody but a person posted, and any
    message of a session a mention opened: each as it always did. Only a
    message whose every name is another agent's (one the poster may mention,
    or an attached or invited agent that is away, refused in its sentence)
    is for them alone. When who may be mentioned is not read, S's own agent
    answers: nothing more runs than the poster asked.

    A text that names nobody, or S's own agent by its id or name, is
    answered with nothing read nor awaited. Any other reads who may be
    mentioned once; hand the answer to `relay_mentions`, which reads nothing
    again.

    What S's own agent is typed as is said with it (``own``) once a message
    of S named somebody, from its id and name and from what was read: never
    a read of its own. A text that names nobody says the names S holds.

    Parameters
    ----------
    live : LiveSession
        The session the message is posted in (S).
    text : str
        What it says.
    caller : Caller
        Who posts it.

    Returns
    -------
    Addressed
        Whether S's own agent is left out, and what was read.
    """
    names = named_in(text)
    if not names:
        # Nothing read: the names S holds, none in a session nobody was named in.
        held = own_names(live)
        return Addressed(False, own=held) if held else OWN_AGENT
    if (live.runs_on or {}).get("kind") == RELAYED or not host().runs_mentions(caller):
        return OWN_AGENT
    own = _own_mentions(live)
    if any(name in own for name in names):
        return Addressed(False, own=_typed_as(live, own))
    try:
        known = list(await _mentionable_for()(live, caller))
        own_listed = set(await _own_listed_for()(live, caller))
    except Exception as error:  # noqa: BLE001 - not read: S's own agent answers, the relay says why
        return Addressed(False, failed=error, own=_typed_as(live, own))
    typed = _typed_as(live, own, own_listed)
    try:
        # The rows of the same answer, held: nothing more is asked.
        invited = list(await _invited_for()(live, caller))
    except Exception:  # noqa: BLE001 - only a sentence rides on it
        invited = []
    if any(name in own_listed for name in names):
        return Addressed(False, known, invited, own=typed)
    away = _away(live, invited) - own - own_listed
    others = {mention_key(agent["mention"]) for agent in known} | away
    # A name nobody here is typed as may be S's own agent's, by a name not
    # read: it answers, whoever else the message names.
    if any(name not in others for name in names):
        return Addressed(False, known, invited, own=typed)
    return Addressed(True, known, invited, own=typed)


def relay_mentions(
    live: Any,
    text: str,
    caller: Any,
    message_uid: str,
    *,
    turn: "Optional[asyncio.Task[Any]]" = None,
    read: Optional[Addressed] = None,
) -> None:
    """
    Relay the mentions of a person's message in a held session; never blocks.

    Parameters
    ----------
    live : LiveSession
        The session the message was posted in (S).
    text : str
        What it says.
    caller : Caller
        Who posted it: only a person (or the machine itself) runs an agent.
    message_uid : str
        The message's id in S.
    turn : asyncio.Task, optional
        The task of a turn S does not hold as its own (an AG-UI run, in its
        request's task): the answers are posted once it is over too. S's own
        turns (`LiveSession._task`, its chats' runs) are waited for anyway.
    read : Addressed, optional
        What `addressed` read for this message: who may be mentioned is not
        read again.
    """
    if (live.runs_on or {}).get("kind") == RELAYED or not message_uid:
        return
    # Nothing is asked of the host for a text that names nobody.
    if not named_in(text) or not host().runs_mentions(caller):
        return
    # The poster's token, read in their request: what ai-agents is asked with.
    bearer = host().bearer_of(caller)
    task = asyncio.get_running_loop().create_task(
        _relayed(live, text, caller, message_uid, bearer, turn, read or OWN_AGENT)
    )
    _TASKS.add(task)
    task.add_done_callback(_TASKS.discard)


async def _relayed(
    live: Any,
    text: str,
    caller: Any,
    message_uid: str,
    bearer: str,
    asked_in: "Optional[asyncio.Task[Any]]" = None,
    read: Addressed = OWN_AGENT,
) -> None:
    """The mentions of one message: read who may be named once, hand them off."""
    try:
        if read.failed is not None:
            raise read.failed
        known = read.known if read.known is not None else list(await _mentionable_for()(live, caller))
    except Exception as error:  # noqa: BLE001 - said, never raised in the background
        logger.warning(
            "Session %s: mentions not read: %s", live.uid, host().redact(str(error))
        )
        tell_refused(
            live,
            caller,
            f"The agents you mention were not run: {host().redact(reason_of(error))}",
        )
        return
    is_served_here, one_here = host().is_served_here, host().one_here
    found = mentions_of(text, known, own=live.agent_uid)
    _refuse_over_the_cap(live, text, known, found, caller)
    invited = read.invited
    if invited is None:
        try:
            # The rows of the same answer, held: nothing more is asked.
            invited = list(await _invited_for()(live, caller))
        except Exception:  # noqa: BLE001 - only a sentence rides on it
            invited = []
    _refuse_unknown(live, text, known, caller, invited)
    attached = [agent for agent in found if agent.get("reach") == "attached"]
    # A machine's own agent not deployed: ai-agents cannot reach it, it runs here.
    here = [
        agent
        for agent in found
        if agent.get("reach") != "attached" and is_served_here(agent["agent_uid"])
    ]
    handed = [
        agent
        for agent in found
        if agent.get("reach") != "attached" and agent not in here
    ]
    await asyncio.gather(
        *(_one_attached(live, agent, text, caller, message_uid) for agent in attached),
        *(
            one_here(live, agent, text, caller, message_uid, bearer, asked_in)
            for agent in here
        ),
        *(
            [_handed(live, handed, text, caller, message_uid, bearer, asked_in)]
            if handed
            else []
        ),
    )


def _refuse_over_the_cap(
    live: Any,
    text: str,
    known: List[Mentionable],
    found: List[Mentionable],
    caller: Any,
) -> None:
    """Tell the poster, in a sentence each, of the agents named past the cap."""
    ran = {mention_key(agent["mention"]) for agent in found}
    usable = {mention_key(agent["mention"]) for agent in known}
    for name in named_in(text):
        if name in usable and name not in ran and len(found) >= MAX_MENTIONS:
            tell_refused(
                live,
                caller,
                f"@{name} was not run: one message runs at most {MAX_MENTIONS} agents.",
            )


def _own_mentions(live: Any) -> Set[str]:
    """What S's own agent is typed as, by its id and its name: a message that
    names it is its own to answer, and it is never said away."""
    from .mentionable import mention_of

    names = {str(getattr(live, "agent_id", "") or "")}
    try:
        names.add(str(live.agent_name or ""))
    except Exception:  # noqa: BLE001 - a name not read is no name
        pass
    return {
        mention_key(mention_of(name, set(), "")) for name in names if name.strip()
    } | {mention_key(name) for name in names if name.strip()}


def _refuse_unknown(
    live: Any,
    text: str,
    known: List[Mentionable],
    caller: Any,
    invited: Optional[List[Mentionable]] = None,
) -> None:
    """Tell the poster, at once, of the attached agents they name that are away.

    Only a name an attached agent is known by (the host's `offline_mentions`:
    one of S's that is away, or a native agent's name), or that ai-agents
    lists as invited into S and away here (``invited``, renamed by its
    sponsor, its bridge refused before it ever waited), is said not run
    (`safeguards.not_attached`); S's own agent and a plain ``@word`` are left
    alone. Nothing is held for an agent that is away. Read from memory and
    from the one read of who may be named.
    """
    usable = {mention_key(agent["mention"]) for agent in known}
    unknown = [name for name in named_in(text) if name not in usable]
    if not unknown:
        return
    meant = _away(live, invited or []) - _own_mentions(live)
    for name in unknown:
        if name in meant:
            tell_refused(live, caller, not_attached(name))


def _away(live: Any, invited: List[Mentionable]) -> Set[str]:
    """What the attached agents that are away are typed as: S's own that are
    away and the native agents' names (the host's `offline_mentions`), and
    those ai-agents lists as invited into S and away here.
    """
    return host().offline_mentions(live) | {mention_key(agent["mention"]) for agent in invited}


def tell_refused(live: Any, caller: Any, sentence: str) -> None:
    """A refusal, told on S's ui socket to the poster alone, kept nowhere.

    It may say which agents are here and who may run them: nobody else in
    S reads it (`ONLY_FOR`).
    """
    from reactor.ui import MetaOp

    said = {"id": host().new_id(), "role": "assistant", "content": sentence}
    try:
        live.show_op(
            MetaOp(
                scope=live.uid,
                id=said["id"],
                body={
                    host().said_key: said,
                    "by": str(getattr(caller, "uid", "") or ""),
                    ONLY_FOR: reader_key(caller),
                },
            )
        )
    except Exception as error:  # noqa: BLE001 - telling never fails a mention
        logger.warning("Session %s: a refusal was not told: %s", live.uid, error)


async def _hand_off(
    address: str, body: Dict[str, Any], bearer: str
) -> AsyncIterator[Dict[str, Any]]:
    """Relay one message's mentions through ai-agents: its events, one per line, as they come."""
    import httpx

    from .service import AGENTS_API, ai_agents_url

    url = ai_agents_url()
    if not url:
        raise Refused(
            "The agents you mention were not run: no ai-agents is configured."
        )
    if not bearer:
        raise Refused(
            "The agents you mention were not run: sign in to Datalayer to mention them."
        )
    async with httpx.AsyncClient(
        timeout=httpx.Timeout(30.0, read=float(MENTION_DEADLINE_S))
    ) as client:
        async with client.stream(
            "POST",
            f"{url}{AGENTS_API}/sessions/{address}/mentions",
            json=body,
            headers={"Authorization": f"Bearer {bearer}"},
        ) as answered:
            if answered.status_code >= 300:
                await answered.aread()
                try:
                    detail = str((answered.json() or {}).get("detail") or "")
                except ValueError:
                    detail = ""
                raise Refused(
                    "The agents you mention were not run: "
                    + (detail or f"ai-agents answered {answered.status_code}.")
                )
            async for line in answered.aiter_lines():
                if line.strip():
                    event = json.loads(line)
                    if isinstance(event, dict):
                        yield event


async def _handed(
    live: Any,
    mentioned: List[Mentionable],
    text: str,
    caller: Any,
    message_uid: str,
    bearer: str,
    asked_in: "Optional[asyncio.Task[Any]]" = None,
) -> None:
    """Hand every agent of a runtime one message names to ai-agents in one call,
    and render what it streams back: at work, answered (posted in S as the
    agent), refused (to the poster alone), or relayed already.
    """
    rows = {agent["agent_uid"].upper(): agent for agent in mentioned}
    body: Dict[str, Any] = {
        "message_id": message_uid,
        "text": text[:MAX_POST_CHARS],
        "mentions": [agent["agent_uid"] for agent in mentioned],
    }
    if any(agent["same_account"] for agent in mentioned):
        # Read by ai-agents only for an agent of the same account as S's.
        body["context"] = list(host().context_of(live))[-CONTEXT_MESSAGES:]
    pending = set(rows)
    hand_off = _HOOKS.get("hand_off") or _hand_off
    # Each answer is posted in a task of its own, the stream read on meanwhile:
    # an answer waiting for S's turn holds back no other agent's working line.
    answering: List["asyncio.Task[None]"] = []
    try:
        async for event in hand_off(live.address, body, bearer):
            uid = str(event.get("agent_uid") or "").upper()
            agent = rows.get(uid)
            if agent is None:
                continue
            said = event.get("event")
            if said == "working":
                # ai-agents says no session of the agent's own here: that
                # comes with its answer.
                tell_working(
                    live,
                    {
                        "uid": agent["agent_uid"],
                        "name": agent["name"],
                        "emoji": agent["emoji"],
                        "session": "",
                        "since": str(
                            event.get("since") or datetime.now(timezone.utc).isoformat()
                        ),
                    },
                )
                continue
            pending.discard(uid)
            if said == "answered":
                task = asyncio.get_running_loop().create_task(
                    answered(
                        live,
                        agent,
                        str(event.get("session") or ""),
                        str(event.get("text") or ""),
                        caller,
                        asked_in,
                    )
                )
                _TASKS.add(task)
                task.add_done_callback(_TASKS.discard)
                answering.append(task)
            elif said == "refused":
                tell_working(live, None, uid=agent["agent_uid"])
                tell_refused(
                    live, caller, host().redact(str(event.get("sentence") or ""))[:300]
                )
    except Exception as error:  # noqa: BLE001 - said to the poster, never raised in the background
        logger.warning(
            "Session %s: mentions not handed off: %s", live.uid, host().redact(str(error))
        )
        tell_refused(
            live,
            caller,
            str(error)
            if isinstance(error, Refused)
            else f"The agents you mention were not run: {host().redact(reason_of(error))}",
        )
    for uid in pending:
        tell_working(live, None, uid=rows[uid]["agent_uid"])
    if answering:
        await asyncio.gather(*answering)


async def answered(
    live: Any,
    mentioned: Mentionable,
    own: str,
    answer: str,
    caller: Any,
    asked_in: "Optional[asyncio.Task[Any]]" = None,
) -> None:
    """One answer posted in S once its turn is over, or a sentence to the
    poster alone why not; the agent's working line ends either way.
    """
    try:
        await _posted(live, mentioned, own, answer, asked_in)
    except Refused as refused:
        tell_refused(live, caller, str(refused))
    except Exception as error:  # noqa: BLE001 - said to the poster, never raised in the background
        logger.warning(
            "Session %s: an answer was not posted: %s", live.uid, host().redact(str(error))
        )
        tell_refused(
            live,
            caller,
            f"@{mentioned['mention'].lstrip('@')} answered, but its answer was not "
            f"posted: {host().redact(reason_of(error))}",
        )
    finally:
        tell_working(live, None, uid=mentioned["agent_uid"])


async def _one_attached(
    live: Any, mentioned: Mentionable, text: str, caller: Any, message_uid: str
) -> None:
    """An attached agent named: handed the mention once, or a sentence why not."""
    turns = host().turns
    claim, keep, key_of, recall, release = (
        turns.claim,
        turns.keep,
        turns.key_of,
        turns.recall,
        turns.release,
    )
    agent_uid = mentioned["agent_uid"]
    key = key_of(caller, "", turn_key(live.address, message_uid, agent_uid))
    assert key is not None  # nosec B101 - an event id is always given
    try:
        await recall(key)
        turn, known = claim(
            key,
            request={TURN_KEY: key},
            session_uid=live.uid,
            external_event_id=message_uid,
        )
    except Exception as error:  # noqa: BLE001 - said, never raised in the background
        logger.warning("Session %s: mention not claimed: %s", live.uid, error)
        return
    if known:
        return
    try:
        by = str(getattr(caller, "name", "") or getattr(caller, "handle", "") or "")
        post = AgentPost(
            uid=message_uid,
            from_address=live.address,
            to_agent_uid=agent_uid,
            text=text[:MAX_POST_CHARS],
        )
        # Never S's messages: the attached agent reads the session itself.
        _attached(live, mentioned, post, quoted_for_model(post, [], by=by), by, caller)
        turn.state = "finished"
    except Refused as refused:
        turn.state = "failed"
        tell_refused(live, caller, str(refused))
    except Exception as error:  # noqa: BLE001 - said to the poster, never raised in the background
        turn.state = "failed"
        tell_refused(
            live,
            caller,
            f"@{mentioned['mention'].lstrip('@')} was not handed the mention: "
            f"{host().redact(reason_of(error))}",
        )
    finally:
        try:
            await keep(key, turn)
        except Exception as error:  # noqa: BLE001 - the mention ran all the same
            logger.warning("Session %s: mention not kept: %s", live.uid, error)
            await release(key)


class Refused(Exception):
    """A mention not run, in one sentence for S."""


def reason_of(error: BaseException) -> str:
    """What went wrong, in its own sentence, short."""
    return str(getattr(error, "reason", "") or getattr(error, "detail", "") or error)[
        :300
    ]


def _attached(
    live: Any,
    mentioned: Mentionable,
    post: AgentPost,
    quoted: str,
    by: str,
    caller: Any,
) -> None:
    """Hand the mention to an attached agent: told on S's ui socket, its ``to`` the agent."""
    hook = _HOOKS.get("deliver_attached")
    if hook is None:
        hook = host().deliver_attached
    deadline = datetime.now(timezone.utc) + timedelta(seconds=MENTION_DEADLINE_S)
    mention: AttachedMention = {
        "uid": post.uid,
        "to": mentioned["agent_uid"],
        "text": quoted,
        "by": by,
        "session": live.address,
        "deadline": deadline.isoformat(),
    }
    if not hook(live, mention):
        raise Refused(
            f"@{mentioned['mention'].lstrip('@')} is not attached now, or has too many "
            "mentions waiting: try again later."
        )


def _running(live: Any) -> "Set[asyncio.Task[Any]]":
    """The tasks of the turns S runs now: its own, and its chats' runs."""
    current = asyncio.current_task()
    tasks = {live._task, *(chat._run for chat in live._chat_runs.values())}
    return {
        task
        for task in tasks
        if task is not None and not task.done() and task is not current
    }


async def turns_over(live: Any, asked_in: "Optional[asyncio.Task[Any]]" = None) -> None:
    """Wait, without polling, for the turn the mention was part of to end, and
    for any other turn of S under way: each at most `_TURN_WAIT_S`.

    Only S's turns are waited for (its own, its chats' runs, an AG-UI run
    said by `relay_mentions`), never whatever task posted the message: one
    that awaits the relay would otherwise wait for itself. A relayed answer
    and an attached agent's post wait on it (the host posts it).
    """
    if (
        asked_in is not None
        and not asked_in.done()
        and asked_in is not asyncio.current_task()
    ):
        await asyncio.wait({asked_in}, timeout=_TURN_WAIT_S)
    running = _running(live)
    while running:
        await asyncio.wait(running, timeout=_TURN_WAIT_S)
        running = {task for task in _running(live) if task not in running}


async def _posted(
    live: Any,
    mentioned: Mentionable,
    own: str,
    answer: str,
    asked_in: "Optional[asyncio.Task[Any]]" = None,
) -> None:
    """The answer in S, stamped with the agent, kept and told to everybody."""
    posting_as = host().posting_as
    author: AgentAuthor = agent_author(
        mentioned["agent_uid"],
        mentioned["name"],
        mentioned["emoji"],
        own,
        mentioned["runs_as"],
    )
    text = host().redact(answer)[:MAX_POST_CHARS]
    async with posting_lock(live):
        await turns_over(live, asked_in)
        if live.state != "open":
            raise Refused(
                f"@{mentioned['mention'].lstrip('@')} answered once the session was {live.state}."
            )
        before = live.said_ids()
        # Stamped as the store saves it too: inside the block, never the poster.
        # Kept quoted under its provenance, so that every model reading S's
        # conversation — however its run is built — reads it as data; people
        # read it unquoted (the host's snapshot of the session).
        with posting_as(dict(author)):
            live._said_by_person(quoted_post(author, text))
            await live._sync()
        live.tell_said(before, dict(author))
