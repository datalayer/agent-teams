# Copyright (c) 2025-2026 Datalayer, Inc.
#
# BSD 3-Clause License

"""The agents a poster may mention in a session: `mentionable_for`.

Who may be mentioned is decided by ai-agents, the one place that knows every
deployment, who may open it and the account it runs as
(``GET /api/ai-agents/v1/agents/sessions/{address}/mentionable``, asked with
the poster's own token): the agents they may open a session of now, never the
session's own. The agents attached to the session are added from its
ledger, in memory (the host's `attached_mentionables`), renamed when their mention collides
with one ai-agents gave.

**A machine's own agents.** ai-agents cannot reach a person's own machine:
on a runtime serving no deployment, the agents it holds that were never
deployed are added for the machine itself and the runtime's person, read in
this process (the host's `agents_here`), and a mention of one runs here.

**One bounded read.** One request per poster and session at most every
`LISTED_SECONDS`; ai-agents answers it in three bounded reads of its own. The
answer holds at most `MENTIONABLE_ROWS` agents. ``same_account`` says an agent
runs as the same account as S's own agent: only then is it sent S's recent
messages with a mention.
"""

from __future__ import annotations

import re
import time
from typing import Any, Awaitable, Callable, Dict, List, Optional, Set, Tuple, cast

from .contract import MENTIONABLE_ROWS, Mentionable
from .host import host
from .names import mention_key

__all__ = [
    "own_listed_for",
    "LISTED_SECONDS",
    "NotListed",
    "forget",
    "mention_of",
    "invited_for",
    "mentionable_for",
    "use_lister",
]

#: What a mention may hold of a name: lowercase letters, digits and dashes.
_NOT_MENTIONABLE = re.compile(r"[^a-z0-9]+")

#: How long the list ai-agents answered a poster in a session is used again.
LISTED_SECONDS = 30.0

#: The lists held, at most.
_HELD = 500

#: Who answers the list: `_ask_ai_agents`, or a test's (`use_lister`).
Lister = Callable[[str, str], Awaitable[List[Mentionable]]]
_LISTER: Dict[str, Lister] = {}

#: (poster, session address) -> (when, the list ai-agents answered).
_LISTED: Dict[Tuple[str, str], Tuple[float, List[Mentionable]]] = {}


def use_lister(lister: Optional[Lister]) -> None:
    """
    Say who answers the agents a poster may mention, in place of ai-agents.

    Parameters
    ----------
    lister : callable or None
        ``(session address, bearer) -> Awaitable[list of Mentionable]``;
        ``None`` asks ai-agents again.
    """
    if lister is None:
        _LISTER.pop("lister", None)
    else:
        _LISTER["lister"] = lister
    _LISTED.clear()


def forget() -> None:
    """Forget the lists held (a test)."""
    _LISTED.clear()


def mention_of(name: str, taken: Set[str], agent_uid: str) -> str:
    """
    What is typed to name an agent: ``@researcher`` for *Researcher*.

    Parameters
    ----------
    name : str
        The agent's name.
    taken : set of str
        The mentions already given in the same answer; the one returned is
        added to it.
    agent_uid : str
        The agent's ULID: an agent whose name gives a mention already taken
        is told apart by the end of it.

    Returns
    -------
    str
        The mention, ``@`` and lowercase letters, digits and dashes.
    """
    slug = _NOT_MENTIONABLE.sub("-", name.lower()).strip("-")[:40] or "agent"
    said = f"@{slug}"
    if said in taken:
        said = f"@{slug}-{agent_uid[-4:].lower()}"
    taken.add(said)
    return said


class NotListed(Exception):
    """Who may be mentioned was not answered: the status to answer, and why."""

    def __init__(self, status: int, reason: str):
        """Keep the status to answer and the sentence that says why."""
        self.status = status
        self.reason = reason
        super().__init__(reason)


async def _ask_ai_agents(address: str, bearer: str) -> List[Mentionable]:
    """The list ai-agents answers; `NotListed` (503) when it does not answer one."""
    import httpx

    from .service import AGENTS_API, ai_agents_url

    url = ai_agents_url()
    if not url:
        raise NotListed(
            503, "Who may be mentioned cannot be asked: no ai-agents is configured."
        )
    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            answered = await client.get(
                f"{url}{AGENTS_API}/sessions/{address}/mentionable",
                headers={"Authorization": f"Bearer {bearer}"},
            )
    except httpx.HTTPError as error:
        raise NotListed(
            503, f"ai-agents could not be asked who may be mentioned: {error}."
        ) from None
    if answered.status_code >= 300:
        try:
            detail = str((answered.json() or {}).get("detail") or "")
        except ValueError:
            detail = ""
        raise NotListed(
            503,
            detail
            or f"ai-agents did not say who may be mentioned ({answered.status_code}).",
        )
    said = answered.json() or {}
    agents = said.get("agents")
    if not isinstance(agents, list):
        raise NotListed(503, "ai-agents did not say who may be mentioned.")
    # What the poster types the session's own agent as, said apart from the
    # rows: kept beside them as rows of its own reach, nobody is offered.
    own = said.get("own")
    return [
        *agents,
        *(
            cast(
                Mentionable,
                {"agent_uid": "", "name": "", "mention": str(mention), "reach": OWN},
            )
            for mention in (own if isinstance(own, list) else [])
            if mention
        ),
    ]


async def _listed(live: Any, caller: Any) -> List[Mentionable]:
    """The agents ai-agents lets the poster mention in S, held `LISTED_SECONDS`."""
    bearer = host().bearer_of(caller)
    if not bearer:
        return []
    keyed = (str(getattr(caller, "uid", "") or ""), str(live.address))
    now = time.monotonic()
    held = _LISTED.get(keyed)
    if held is not None and now - held[0] < LISTED_SECONDS:
        return list(held[1])
    lister = _LISTER.get("lister") or _ask_ai_agents
    # Absent, a row's reach is the runtime's.
    rows = [
        cast(Mentionable, {"reach": "runtime", **row})
        for row in await lister(str(live.address), bearer)
    ]
    if len(_LISTED) >= _HELD:
        _LISTED.pop(next(iter(_LISTED)))
    _LISTED[keyed] = (now, rows)
    return list(rows)


#: How the name of a session's own agent is kept among the rows read
#: (``reach``): never listed, never run by a mention (`own_listed_for`).
OWN = "own"

#: How ai-agents marks an agent invited into the session (``reach``): never
#: run, only told away when it is not present here (`invited_for`).
INVITED = "invited"


async def invited_for(live: Any, caller: Any) -> List[Mentionable]:
    """
    The agents invited into a session that are away from it now.

    Read from the answer `mentionable_for` read (ai-agents' rows marked
    ``reach: "invited"``, held `LISTED_SECONDS`): nothing more is asked. One
    whose agent the session's ledger holds present is left out: it answers.

    Parameters
    ----------
    live : LiveSession
        The session.
    caller : Caller
        Who posted.

    Returns
    -------
    list of Mentionable
        The rows of ai-agents, as it said them.
    """
    if getattr(caller, "kind", "") not in ("person", "local"):
        return []
    present = host().attached_present(live)
    return [
        row
        for row in await _listed(live, caller)
        if row.get("reach") == INVITED
        and str(row.get("agent_uid") or "").upper() not in present
    ]


async def own_listed_for(live: Any, caller: Any) -> Set[str]:
    """
    What ai-agents types a session's own agent as, compared form (`names.mention_key`).

    Read from the answer `mentionable_for` read (held `LISTED_SECONDS`):
    nothing more is asked. ai-agents says it beside its rows (``own``), in
    no row of them: `mentionable_for` never lists S's own agent; a message
    that names it is its own to answer (`relay.addressed`).

    Parameters
    ----------
    live : LiveSession
        The session.
    caller : Caller
        Who posted.

    Returns
    -------
    set of str
        Empty when ai-agents says no name for it.
    """
    if getattr(caller, "kind", "") not in ("person", "local"):
        return set()
    own = str(live.agent_uid or "").upper()
    return {
        mention_key(str(row.get("mention") or ""))
        for row in await _listed(live, caller)
        if row.get("mention")
        and (
            row.get("reach") == OWN or str(row.get("agent_uid") or "").upper() == own
        )
    }


async def mentionable_for(live: Any, caller: Any) -> List[Mentionable]:
    """
    The agents a caller may mention in a held session (`MentionableFor`).

    Parameters
    ----------
    live : LiveSession
        The session S, which the caller may post in (the route checked it).
    caller : Caller
        Who asks: a person, or the machine itself, mentions; anybody else
        (an embed, a visitor, a host, a channel's writer) mentions nobody.

    Returns
    -------
    list of Mentionable
        At most `MENTIONABLE_ROWS`, by name; never S's own agent.

    Raises
    ------
    NotListed
        When ai-agents did not answer (503): no list is answered rather than
        a wrong one.
    """
    if getattr(caller, "kind", "") not in ("person", "local"):
        return []
    said = [
        row
        for row in await _listed(live, caller)
        if row["agent_uid"] != live.agent_uid
        and row.get("reach") not in (INVITED, OWN)
    ]
    taken: Set[str] = {row["mention"] for row in said}
    listed = {str(row["agent_uid"]).upper() for row in said}
    for row in host().agents_here(live, caller, listed):
        said.append(
            {**row, "mention": mention_of(row["name"], taken, row["agent_uid"])}
        )
    said.extend(_attached(live, caller, taken))
    said.sort(key=lambda row: (row["name"].lower(), row["mention"]))
    return said[:MENTIONABLE_ROWS]


def _attached(live: Any, caller: Any, taken: Set[str]) -> List[Mentionable]:
    """
    The agents attached to the session, from its ledger in memory.

    Parameters
    ----------
    live : LiveSession
        The session.
    caller : Caller
        Who asks: a person, or the machine itself, mentions them.
    taken : set of str
        The mentions of the runtime's agents: an attached agent's that
        collides takes its sponsor's handle, then the end of its uid.

    Returns
    -------
    list of Mentionable
        Each with ``reach: "attached"``.
    """
    if getattr(caller, "kind", "") not in ("person", "local"):
        return []
    rows: List[Mentionable] = []
    for row in host().attached_mentionables(live):
        mention = row["mention"]
        if mention in taken:
            sponsor = _NOT_MENTIONABLE.sub("-", row["runs_as"]["handle"].lower())
            mention = f"{mention}-{sponsor.strip('-')}"
        if mention in taken:
            mention = f"{mention}-{row['agent_uid'][-4:].lower()}"
        taken.add(mention)
        rows.append({**row, "mention": mention})
    return rows
