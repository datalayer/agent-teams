# Copyright (c) 2025-2026 Datalayer, Inc.
#
# BSD 3-Clause License

"""``agent-teams sessions …``: a team run as a session (MH-22, MH-41).

A team session is one run of a team — the root execution the control plane
runs it under, its id the session's — that owns one session per seat, kept
across the run's tasks. The verbs are ``agent sessions …``'s, at the team's
level, one API shape at both levels: a team session row is the run (its
execution id, team, owner, state, lineage) plus its seats, each with its
session (uid, address, state, agent, turns).

On Datalayer a seat's session is a session of the seat's agent on a runtime,
addressed ``<AGENT_ULID>:<SESSION_ULID>``: an open or paused one is the
Operator's, read through Runtimes (``GET /api/runtimes/v1/sessions/{uid}``,
its address, agent and runtime); an ended one is the conversation ai-agents
keeps (``GET /api/ai-agents/v1/agents/sessions?state=ended``, read whole at
``…/sessions/{address}/conversation``).

- ``list [--team] [--all]``, ``show <execution>``: the caller's team sessions,
  the run's state mapped from the execution's (``created``, ``assigned``,
  ``running``, ``waiting``, ``retrying`` → ``open``; ``paused`` → ``paused``;
  ``completed``, ``failed``, ``cancelled``, ``terminated`` → ``ended``; any
  other word refused), the seats' sessions read by the uids the run carries
  (each seat's child execution's attempt, MH-P05) — the control plane keeps
  no copy;
- ``resume <execution>``: the run goes on (``executions.resume``) and each
  seat's session with it; an ended run is not resumed — clone it to go on;
- ``swap <execution> --seat <id> --agent <spec>``: the seat's session swapped
  and the supervisor steered with the sentence; refused while the seat's turn
  runs (409), for a seat whose session is not the run's (422);
- ``clone <execution> [--title] [--seat <id> --at <turn>]``: a new team session,
  ``paused``, each seat's session forked on the runtime that holds it
  (``POST {runtime}/api/v1/agents/{agent}/sessions/{session}/fork``); an
  ended seat session's kept conversation imported onto its agent under a new
  uid (``PUT …/sessions/{new}/conversation``); no workspace forked;
- ``export <execution> [--out file]``: the team, then each seat's
  conversation as its runtime exports it, refused naming the seats that kept
  no session;
- ``import <file> --runtime <uid>``: the inverse, a new team session ``paused``
  whose seats are the file's conversations imported onto the runtime's agents
  as new sessions;
- ``end <execution>``: the run ended and its seats' sessions with it.

``--local`` reads and writes a self-hosted server's stores (the files of
``agent_teams.sessions``) instead of Datalayer's sessions, for ``list``,
``show``, ``resume``, ``swap``, ``clone`` and ``end``. Every refusal is a
sentence that says what to do instead; nothing falls back to a default.
"""

from __future__ import annotations

import hashlib
import json
import uuid
from collections.abc import Mapping, Sequence
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

import typer
from datalayer_core.cli.commands.contents import OutputFormat
from datalayer_core.cli.commands.orchestration_common import (
    OrchestrationCommandError,
    account_option,
    call,
    client,
    console,
    emit,
    orchestration_command,
    output_option,
)
from datalayer_core.orchestration import (
    Execution,
    ExecutionsResume,
    ExecutionsTerminate,
)
from rich.table import Table

from .sessions import (
    FileSessionStore,
    SessionRefused,
    TeamSessionStore,
    check_state,
    new_uid,
)

#: The keys of a conversation export, as a runtime answers and imports it.
EXPORT_KEYS = ("address", "agent_uid", "session_uid", "details", "revision", "messages", "usage")

#: The session's state a run's execution state maps to (MH-22); any other word is refused.
EXECUTION_TO_SESSION: Mapping[str, str] = {
    "created": "open",
    "assigned": "open",
    "running": "open",
    "waiting": "open",
    "retrying": "open",
    "paused": "paused",
    "completed": "ended",
    "failed": "ended",
    "cancelled": "ended",
    "terminated": "ended",
}

#: Runtimes' routes: the Operator's open and paused sessions, and the runtimes.
RUNTIMES_SESSIONS = "/api/runtimes/v1/sessions"
RUNTIMES = "/api/runtimes/v1/runtimes"

#: ai-agents' routes of the sessions no runtime holds: the ended ones' kept conversations.
KEPT_SESSIONS = "/api/ai-agents/v1/agents/sessions"

#: A runtime's routes of its agents and their sessions.
AGENT_ROUTES = "/api/v1/agents"
RUNTIME_AGENTS = "/api/v1/runtime-agents"

#: The control plane's routes the verbs open a run from a team session and swap a seat through.
ORCHESTRATION = "/api/ai-agents/v1/orchestration"

#: The file format a team session travels as: the team, then each seat's conversation.
FORMAT = "agent-teams-session/1"

#: Replaced by the key derived from the command before it is sent.
_PENDING_KEY = "pending"


def _now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def session_state_of(word: Any) -> str:
    """The team session's state from the run's execution state, or a refusal naming the words."""
    said = str(getattr(word, "value", word) or "")
    state = EXECUTION_TO_SESSION.get(said)
    if state is None:
        raise OrchestrationCommandError(
            f"There is no execution state {said!r} to read a team session's state from: one of "
            + ", ".join(EXECUTION_TO_SESSION)
            + "."
        )
    return state


def team_of(execution: Execution) -> tuple[str, str]:
    """``(team, seat)`` of an execution whose agent id names a seat; ``("", "")`` otherwise."""
    agent_id = execution.agent.agent_id
    if not agent_id.startswith("team:"):
        return "", ""
    team, _, seat = agent_id[len("team:") :].partition("/")
    return team, seat


def _catalogue_team(team_id: str) -> Any:
    """The catalogued team spec, or a refusal (422) that names the catalogue."""
    try:
        from agent_runtimes.specs import teams
    except ImportError as error:
        raise OrchestrationCommandError(
            "The team catalogue ships with agent-runtimes: `pip install agent-runtimes` to read a team's seats."
        ) from error
    team = teams.get_team_spec(team_id)
    if team is None:
        raise OrchestrationCommandError(
            f"No team '{team_id}' is catalogued: `agent-teams list` lists them."
        )
    return team


# ---------------------------------------------------------------------------
# Where the seats' sessions are: the platform's record, or the local files
# ---------------------------------------------------------------------------


def _asked(the_client: Any, method: str, url: str, body: Any = None) -> tuple[int, Any]:
    """``(status, answer)`` of one call as the person: a refusal answered, not raised."""
    try:
        response = the_client._fetch(url, method=method, json=body)
    except Exception as error:  # a refusal carries its response; anything else is said
        response = getattr(error.__cause__, "response", None) or getattr(error, "response", None)
        if response is None:
            raise OrchestrationCommandError(str(error)) from error
    status = int(getattr(response, "status_code", 200) or 200)
    try:
        answered = response.json()
    except ValueError:
        answered = {"detail": str(getattr(response, "text", "") or "")}
    return status, answered


def _refusal(status: int, answered: Any, what: str) -> OrchestrationCommandError:
    detail = answered.get("detail") if isinstance(answered, Mapping) else answered
    if isinstance(detail, Mapping):
        detail = detail.get("message") or detail
    return OrchestrationCommandError(f"{what} ({status}): {str(detail)[:400]}")


def live_row(answer: Mapping[str, Any]) -> dict[str, Any]:
    """An open or paused session as the Operator answers it, in a seat's terms."""
    runs = answer.get("runs") or {}
    placement = answer.get("placement") or {}
    return {
        "uid": str(answer.get("session_uid") or ""),
        "address": str(answer.get("address") or ""),
        "agent_uid": str(answer.get("agent_uid") or ""),
        "runtime_uid": str(answer.get("runtime_uid") or placement.get("runtimeUid") or ""),
        "state": str(answer.get("state") or "open"),
        "agent": str(runs.get("agentSpecId") or ""),
        "harness": None,
        "turns": int(answer.get("turns") or 0),
        "title": str(answer.get("title") or ""),
        "opened_by": str(answer.get("opened_by") or ""),
    }


def ended_row(listed: Mapping[str, Any]) -> dict[str, Any]:
    """An ended session as ai-agents lists its kept conversation, in a seat's terms."""
    return {
        "uid": str(listed.get("session_uid") or listed.get("uid") or ""),
        "address": str(listed.get("address") or ""),
        "agent_uid": str(listed.get("agent_uid") or ""),
        "runtime_uid": str(listed.get("runtime_uid") or ""),
        "state": "ended",
        "agent": str(listed.get("agent_spec_id") or listed.get("agent") or ""),
        "harness": None,
        "turns": int(listed.get("turns") or 0),
        "title": str(listed.get("title") or ""),
        "opened_by": "",
    }


def is_user_prompt(message: Mapping[str, Any]) -> bool:
    """Whether a message of an export (Pydantic AI's JSON) is a request the person asked."""
    return message.get("kind") == "request" and any(
        isinstance(part, Mapping) and part.get("part_kind") == "user-prompt"
        for part in message.get("parts") or []
    )


def turns_of(messages: Sequence[Mapping[str, Any]]) -> int:
    """How many turns an export's messages hold: one per request the person asked."""
    return sum(1 for message in messages if is_user_prompt(message))


def messages_up_to_turn(messages: Sequence[Mapping[str, Any]], turn: int) -> int | None:
    """How many of an export's messages its first ``turn`` turns are, or ``None`` when it has fewer."""
    seen = 0
    for index, message in enumerate(messages):
        if is_user_prompt(message):
            seen += 1
            if seen == turn + 1:
                return index
    return len(messages) if seen >= turn else None


class PlatformSessions:
    """The seats' sessions on Datalayer, read and changed as the person: an
    open or paused one as the Operator keeps it (through Runtimes), an ended
    one as ai-agents keeps its conversation; a fork or an import made on the
    runtime that holds the agent."""

    def __init__(self, the_client: Any, account: str | None) -> None:
        self.client = the_client
        self.account = account
        self.ai_agents = str(the_client.urls.ai_agents_url).rstrip("/")
        self.runtimes = str(the_client.urls.runtimes_url).rstrip("/")
        self._ended: dict[str, dict[str, Any]] | None = None

    def session(self, uid: str) -> dict[str, Any] | None:
        """The seat's session by its uid: open or paused, else ended; ``None`` when neither says it."""
        status, answered = _asked(self.client, "GET", f"{self.runtimes}{RUNTIMES_SESSIONS}/{uid}")
        if status == 404:
            return self._ended_session(uid)
        if status >= 300:
            raise _refusal(status, answered, f"Session {uid} could not be read")
        return live_row(answered.get("session") or {})

    def _ended_session(self, uid: str) -> dict[str, Any] | None:
        if self._ended is None:
            me = str(call(lambda: self.client.get_profile()).uid)
            status, answered = _asked(
                self.client,
                "GET",
                f"{self.ai_agents}{KEPT_SESSIONS}?state=ended&opened_by={me}&limit=200",
            )
            if status >= 300:
                raise _refusal(status, answered, "Your ended sessions could not be read")
            self._ended = {}
            for listed in answered.get("sessions") or []:
                row = ended_row(listed)
                self._ended[row["uid"].upper()] = row
        return self._ended.get(str(uid).upper())

    def base(self, runtime_uid: str) -> str:
        """The address of a running runtime's agent-runtimes, or ``""`` when it is not running."""
        if not runtime_uid:
            return ""
        status, answered = _asked(self.client, "GET", f"{self.runtimes}{RUNTIMES}/{runtime_uid}")
        ingress = str(((answered or {}).get("runtime") or {}).get("ingress") or "") if status < 300 else ""
        if not ingress:
            return ""
        from agent_runtimes.client.agent_client import build_agent_runtimes_base_url

        return str(build_agent_runtimes_base_url(ingress)).rstrip("/")

    def live_conversation(self, base: str, agent_uid: str, session_uid: str) -> dict[str, Any]:
        """A session's export, from the runtime that holds it."""
        status, answered = _asked(
            self.client, "GET", f"{base}{AGENT_ROUTES}/{agent_uid}/sessions/{session_uid}/conversation"
        )
        if status >= 300:
            raise _refusal(status, answered, f"Session {agent_uid}:{session_uid}'s conversation could not be read")
        return dict(answered or {})

    def kept_conversation(self, address: str) -> dict[str, Any]:
        """An ended (or with its runtime paused) session's export, as ai-agents keeps it."""
        status, answered = _asked(self.client, "GET", f"{self.ai_agents}{KEPT_SESSIONS}/{address}/conversation")
        if status >= 300:
            raise _refusal(status, answered, f"Session {address}'s kept conversation could not be read")
        # The export itself (what a runtime imports again), without what ai-agents keeps beside it (kind, state, title...).
        return {key: value for key, value in dict(answered or {}).items() if key in EXPORT_KEYS}

    def conversation(self, row: Mapping[str, Any]) -> dict[str, Any]:
        """A seat session's export: from its runtime while one runs it, else as ai-agents keeps it."""
        if row.get("state") != "ended":
            base = self.base(str(row.get("runtime_uid") or ""))
            if base:
                return self.live_conversation(base, str(row["agent_uid"]), str(row["uid"]))
        return self.kept_conversation(str(row["address"]))

    def fork(
        self, base: str, agent_uid: str, session_uid: str, *, at: int | None, title: str | None
    ) -> dict[str, Any]:
        """A new open session of the same agent sharing the history up to ``at`` messages (all unsaid)."""
        body: dict[str, Any] = {"title": title or ""}
        if at is not None:
            body["at"] = at
        status, answered = _asked(
            self.client, "POST", f"{base}{AGENT_ROUTES}/{agent_uid}/sessions/{session_uid}/fork", body
        )
        if status >= 300:
            raise _refusal(status, answered, f"Session {agent_uid}:{session_uid} could not be forked")
        return dict(answered or {})

    def import_(self, base: str, agent_uid: str, exported: Mapping[str, Any]) -> dict[str, Any]:
        """An export imported onto the agent as a new session, under a new uid."""
        uid = new_uid()
        body = {**exported, "session_uid": uid, "address": f"{agent_uid}:{uid}"}
        status, answered = _asked(
            self.client, "PUT", f"{base}{AGENT_ROUTES}/{agent_uid}/sessions/{uid}/conversation", body
        )
        if status >= 300:
            raise _refusal(status, answered, f"A conversation could not be imported onto agent {agent_uid}")
        return dict(answered or {})

    def agent_on(self, base: str, agent_spec_id: str) -> str:
        """The ULID of the agent a runtime serves under ``agent_spec_id``, or ``""``."""
        from agent_runtimes.sessions.remote import agent_uid_of_listing

        status, answered = _asked(self.client, "GET", f"{base}{RUNTIME_AGENTS}")
        if status >= 300:
            raise _refusal(status, answered, "The runtime's agents could not be read")
        return agent_uid_of_listing((answered or {}).get("agents"), agent_spec_id)


class LocalRecord:
    """The seats' sessions in a self-hosted server's files."""

    def __init__(self) -> None:
        self.store = FileSessionStore()
        self.teams = TeamSessionStore()

    def session(self, uid: str) -> dict[str, Any] | None:
        return self.store.describe(uid)

    def copy(
        self, source: str, target: str, *, up_to_turn: int | None = None, title: str | None = None
    ) -> dict[str, Any]:
        try:
            copied = self.store.copy(source, target, up_to_turn=up_to_turn)
        except SessionRefused as refused:
            raise OrchestrationCommandError(refused.reason) from None
        at_turn = up_to_turn or sum(
            1 for e in self.store.entries(source) if e.get("kind") == "turn"
        )
        self.store.append(
            source,
            [
                {
                    "kind": "cloned",
                    "summary": f"Cloned as {target} at turn {at_turn}",
                    "payload": {"to": target, "at_turn": at_turn},
                }
            ],
        )
        entries: list[dict[str, Any]] = [
            {
                "kind": "cloned",
                "summary": f"Cloned from {source} at turn {at_turn}",
                "payload": {"from": source, "at_turn": at_turn},
            }
        ]
        if title:
            entries.append(
                {"kind": "titled", "summary": title, "payload": {"title": title, "archived": False}}
            )
        self.store.append(target, entries)
        return {"from": source, "to": target, "at_turn": at_turn, "copied": copied}


# ---------------------------------------------------------------------------
# The team session row (MH-22)
# ---------------------------------------------------------------------------


def seat_row(seat: str, session: Mapping[str, Any] | None, uid: str = "") -> dict[str, Any]:
    """One seat of a team session, with its session as it is listed, or none."""
    if session is None:
        return {
            "id": seat,
            "session_uid": uid or None,
            "state": None,
            "agent": None,
            "harness": None,
            "turns": 0,
        }
    return {
        "id": seat,
        "session_uid": str(session.get("uid") or uid),
        "state": check_state(str(session["state"])) if session.get("state") else None,
        "agent": str(session.get("agent") or ""),
        "harness": session.get("harness") or None,
        "turns": int(session.get("turns") or 0),
        "title": str(session.get("title") or ""),
        **{
            key: str(session[key])
            for key in ("address", "agent_uid", "runtime_uid")
            if session.get(key)
        },
    }


def platform_team_session(
    the_client: Any,
    root: Execution,
    tree: Sequence[Execution],
    record: PlatformSessions,
    account: str | None,
) -> dict[str, Any]:
    """The run as a team session: its state from the execution's, its seats' sessions read by their uids."""
    team_id, seat = team_of(root)
    if not team_id or seat != "supervisor" or root.parent_execution_id:
        raise OrchestrationCommandError(
            f"Execution {root.execution_id} is not a team run (its agent is {root.agent.agent_id}): "
            "`agent-teams runs` lists the runs."
        )
    team = _catalogue_team(team_id)
    latest: dict[str, tuple[str, str | None]] = {}
    for child in sorted(tree, key=lambda one: str(one.created_at)):
        _, place = team_of(child)
        if child.execution_id == root.execution_id or not place or place == "supervisor":
            continue
        uid = None
        child_id = child.execution_id
        for attempt in call(
            lambda: the_client.get_execution(child_id, account_uid=account)  # noqa: B023 - bound above
        ).attempts:
            if attempt.session_id:
                uid = attempt.session_id
        state = getattr(child.status, "value", str(child.status))
        kept = latest.get(place)
        latest[place] = (state, uid or (kept[1] if kept else None))
    seats: list[dict[str, Any]] = []
    owner = ""
    for member in team.agents:
        state, uid = latest.get(member.id, ("", None))
        if uid:
            read = record.session(uid)
            row = seat_row(member.id, read, uid)
            owner = owner or str((read or {}).get("opened_by") or "")
        else:
            row = seat_row(member.id, None)
        row["execution_state"] = state
        row["turn"] = "running" if state in ("running", "waiting") else "idle"
        seats.append(row)
    return {
        "execution_id": root.execution_id,
        "team": {"id": team.id, "version": str(team.version or "0")},
        "owner": {"uid": owner},
        "state": session_state_of(root.status),
        "execution_state": getattr(root.status, "value", str(root.status)),
        "title": root.objective.goal[:200],
        "seats": seats,
        "lineage": {"forked_from": None, "imported_from": None},
        "started_at": str(root.created_at),
    }


def local_team_session(record: LocalRecord, execution_id: str) -> dict[str, Any]:
    """A team session of the local files, its seats' sessions read from the file store."""
    kept = kept_team_session(record, execution_id)
    if kept is None:
        raise OrchestrationCommandError(
            f"There is no team session {execution_id} in the local store: "
            "`agent-teams sessions list --local` lists them."
        )
    return kept


# ---------------------------------------------------------------------------
# What the verbs share
# ---------------------------------------------------------------------------


def _record(local: bool, account: str | None) -> Any:
    return LocalRecord() if local else PlatformSessions(client(), account)


def _run(
    the_client: Any, execution_id: str, account: str | None
) -> tuple[Execution, list[Execution]]:
    root = call(lambda: the_client.get_execution(execution_id, account_uid=account)).execution
    tree = call(
        lambda: the_client.list_executions(
            root_execution_id=root.root_execution_id, account_uid=account
        )
    )
    return root, list(tree)


def kept_team_session(record: Any, execution_id: str) -> dict[str, Any] | None:
    """A team session kept as a file — a self-hosted run, a clone or an import
    waiting for its run — with its seats' sessions read through `record`; `None`
    when no file says so."""
    row = TeamSessionStore().get(execution_id)
    if row is None:
        return None
    seats = []
    for seat in row.get("seats") or []:
        uid = str(seat.get("session_uid") or "")
        described = record.session(uid) if uid else None
        if described is None and uid:
            # Not listed (yet): what the file says of it.
            described = {**seat, "uid": uid, "state": "", "turns": 0}
        seats.append(seat_row(str(seat["id"]), described, uid))
    return {**row, "state": check_state(str(row.get("state") or "")), "seats": seats}


def _session(local: bool, execution_id: str, account: str | None) -> tuple[dict[str, Any], Any]:
    record = _record(local, account)
    kept = kept_team_session(record, execution_id)
    if kept is not None:
        return kept, record
    if local:
        raise OrchestrationCommandError(
            f"There is no team session {execution_id} in the local store: "
            "`agent-teams sessions list --local` lists them."
        )
    the_client = record.client
    root, tree = _run(the_client, execution_id, account)
    return platform_team_session(the_client, root, tree, record, account), record


def _seat_words(seat: Mapping[str, Any]) -> str:
    if not seat.get("session_uid"):
        return f"{seat['id']}: no session yet"
    return (
        f"{seat['id']}: {seat['session_uid']} {seat['state']} {seat['agent']}"
        + (f" ({seat['harness']})" if seat.get("harness") else "")
        + f" {seat['turns']} turns"
    )


def _print_session(session: Mapping[str, Any]) -> None:
    lineage = session.get("lineage") or {}
    where = ""
    if lineage.get("forked_from"):
        where = f" · cloned from {lineage['forked_from'].get('execution_id')}"
    elif lineage.get("imported_from"):
        where = f" · imported from a file exported {lineage['imported_from'].get('exported_at')}"
    console.print(
        f"{session['execution_id']} · {session['team']['id']} · {session['state']}"
        + (f" ({session['execution_state']})" if session.get("execution_state") else "")
        + where,
        markup=False,
        highlight=False,
    )
    table = Table()
    for column in ("Seat", "Session", "State", "Agent", "Harness", "Turns"):
        table.add_column(column, overflow="fold")
    for seat in session["seats"]:
        table.add_row(
            str(seat["id"]),
            str(seat.get("session_uid") or "—"),
            str(seat.get("state") or "no session yet"),
            str(seat.get("agent") or ""),
            str(seat.get("harness") or ""),
            str(seat.get("turns") or 0),
        )
    console.print(table)


def local_option() -> Any:
    return typer.Option(
        False,
        "--local",
        help="A self-hosted server's sessions, in its files, instead of Datalayer's.",
    )


# ---------------------------------------------------------------------------
# The verbs
# ---------------------------------------------------------------------------

sessions_app = typer.Typer(
    name="sessions",
    help=(
        "A team run as a session: list, show, resume, swap a seat, clone, export, import, end — "
        "the same verbs as `agent sessions`, at the team's level."
    ),
    short_help="List, resume, clone and end team runs as sessions.",
    no_args_is_help=True,
)


@sessions_app.command("list")
@orchestration_command
def list_sessions(
    team_id: Optional[str] = typer.Option(None, "--team", help="Only this team's sessions."),
    all_sessions: bool = typer.Option(
        False, "--all", help="Ended runs too; the ones not over otherwise."
    ),
    limit: int = typer.Option(20, "--limit", "-n", min=1, help="The latest this many."),
    local: bool = local_option(),
    account: Optional[str] = account_option(),
    output: OutputFormat = output_option(),
) -> None:
    """The caller's team sessions: each run, its state, its seats with their sessions."""
    rows: list[dict[str, Any]] = []
    if local:
        record = LocalRecord()
        for row in record.teams.list(team=team_id or ""):
            session = local_team_session(record, str(row["execution_id"]))
            if all_sessions or session["state"] != "ended":
                rows.append(session)
    else:
        record = PlatformSessions(client(), account)
        listed = call(lambda: record.client.list_executions(account_uid=account))
        roots = [
            one
            for one in listed
            if one.depth == 0
            and team_of(one)[1] == "supervisor"
            and (not team_id or team_of(one)[0] == team_id)
        ]
        roots = sorted(roots, key=lambda one: str(one.created_at), reverse=True)
        for root in roots:
            if not all_sessions and session_state_of(root.status) == "ended":
                continue
            tree = [one for one in listed if one.root_execution_id == root.execution_id]
            rows.append(platform_team_session(record.client, root, tree, record, account))
            if len(rows) >= limit:
                break
    rows = rows[:limit]
    if emit({"sessions": rows}, output):
        return
    table = Table(title=f"{len(rows)} team sessions")
    for column in ("Execution", "Team", "State", "Seats", "Started"):
        table.add_column(column, overflow="fold")
    for row in rows:
        table.add_row(
            row["execution_id"],
            row["team"]["id"],
            row["state"],
            "; ".join(_seat_words(seat) for seat in row["seats"]),
            str(row.get("started_at") or "")[:19],
        )
    console.print(table)


@sessions_app.command("show")
@orchestration_command
def show(
    execution_id: str = typer.Argument(
        ..., help="The run: its root execution, as `agent-teams sessions list` lists it."
    ),
    local: bool = local_option(),
    account: Optional[str] = account_option(),
    output: OutputFormat = output_option(),
) -> None:
    """One team session: the run, its state and lineage, each seat with its session."""
    session, _ = _session(local, execution_id, account)
    if emit(session, output):
        return
    _print_session(session)


@sessions_app.command("resume")
@orchestration_command
def resume(
    execution_id: str = typer.Argument(..., help="The paused run: its root execution."),
    goal: Optional[str] = typer.Option(
        None,
        "--goal",
        help="For a cloned or imported team session: the goal its new run works on; the kept title when omitted.",
    ),
    local: bool = local_option(),
    account: Optional[str] = account_option(),
    output: OutputFormat = output_option(),
) -> None:
    """Let a paused run go on.

    Let a paused run go on: the run and each seat's session with it; a clone or an import gets its run.
    """
    session, record = _session(local, execution_id, account)
    if session["state"] == "ended":
        raise OrchestrationCommandError(
            f"Team session {execution_id} ended; an ended run is not resumed — clone it to go on from it "
            f"(`agent-teams sessions clone {execution_id}`)."
        )
    if local:
        raise OrchestrationCommandError(
            f"Team session {execution_id} is a self-hosted server's: resume its run there "
            f"(`agent-teams local resume {session['team']['id']}`); its seats' sessions go on with it."
        )
    if not session.get("execution_state"):
        _resume_as_a_new_run(session, record, execution_id, goal, account, output)
        return
    if session["state"] == "open":
        raise OrchestrationCommandError(f"Team session {execution_id} is open, not paused.")
    command = ExecutionsResume(
        idempotency_key=_PENDING_KEY, execution_id=execution_id, checkpoint_id=None
    )
    from datalayer_core.cli.commands.executions import keyed, show_receipt

    receipt = call(
        lambda: record.client.resume_execution(keyed(command, None), account_uid=account)
    )
    show_receipt(
        receipt,
        output,
        delivered="Received, and the team goes on: each seat's session with it.",
        undelivered="Received; it has not gone on yet.",
    )


def _resume_as_a_new_run(
    session: Mapping[str, Any],
    record: Any,
    execution_id: str,
    goal: Optional[str],
    account: Optional[str],
    output: OutputFormat,
) -> None:
    """A cloned or imported team session, kept as a file, gets its run: a new
    root execution of the team delegated through the control plane's
    `executions.from-session`, carrying each seat's session uid so the seats go
    on from them at their first task (MH-39, MH-40). The file then names the run."""
    if session.get("run_execution_id"):
        raise OrchestrationCommandError(
            f"Team session {execution_id} already runs as {session['run_execution_id']}: "
            f"`agent-teams sessions show {session['run_execution_id']}` follows it."
        )
    sessions = {
        str(one["id"]): str(one["session_uid"]) for one in session["seats"] if one.get("session_uid")
    }
    if not sessions:
        raise OrchestrationCommandError(
            f"Team session {execution_id} has no seat session to go on from: there is nothing to run."
        )
    objective = (goal or "").strip() or str(session.get("title") or "").strip()
    if not objective:
        raise OrchestrationCommandError(
            f"Team session {execution_id} has no goal to run on: say one with `--goal`."
        )
    the_client = record.client
    url = f"{str(the_client.urls.ai_agents_url).rstrip('/')}{ORCHESTRATION}/executions/from-session"
    if account:
        url += f"?account_uid={account}"
    body = {
        "idempotencyKey": f"team-session:{execution_id}:{uuid.uuid4().hex[:12]}",
        "team": str(session["team"]["id"]),
        "objective": {"goal": objective},
        "sessions": sessions,
    }
    response = call(lambda: the_client._fetch(url, method="POST", json=body))
    if response.status_code >= 400:
        detail = _detail(response)
        raise OrchestrationCommandError(
            f"Team session {execution_id} was not opened as a run ({response.status_code}): {detail}"
        )
    answer = response.json()
    run_id = str((answer.get("execution") or {}).get("executionId") or "")
    kept = TeamSessionStore().get(execution_id)
    if kept is not None:
        TeamSessionStore().put({**kept, "state": "open", "run_execution_id": run_id, "resumed_at": _now()})
    shown = {
        "execution_id": execution_id,
        "run_execution_id": run_id,
        "state": "open",
        "sessions": sessions,
        "dispatched": bool(answer.get("dispatched")),
        "detail": answer.get("detail"),
    }
    if emit(shown, output):
        return
    console.print(
        f"Opened run {run_id} from team session {execution_id}: each seat goes on from its session ("
        + ", ".join(f"{seat}: {uid}" for seat, uid in sessions.items())
        + ")."
        + ("" if answer.get("dispatched") else f" Not dispatched yet: {answer.get('detail') or 'no detail'}."),
        markup=False,
        highlight=False,
    )


def _detail(response: Any) -> str:
    """What a refusal says, whatever shape it came in."""
    try:
        body = response.json()
    except ValueError:
        return str(getattr(response, "text", "") or "")[:200]
    detail = body.get("detail") if isinstance(body, dict) else body
    if isinstance(detail, dict):
        return str(detail.get("message") or detail)
    return str(detail)


@sessions_app.command("swap")
@orchestration_command
def swap(
    execution_id: str = typer.Argument(..., help="The run: its root execution."),
    seat: str = typer.Option(..., "--seat", help="The seat whose session is swapped."),
    agent: str = typer.Option(
        ..., "--agent", help="The agentspec the seat's session is bound to from here."
    ),
    local: bool = local_option(),
    account: Optional[str] = account_option(),
    output: OutputFormat = output_option(),
) -> None:
    """Swap a seat's agent in place and tell the supervisor.

    Swap a seat's agent in place and tell the supervisor; refused while the seat's turn runs.
    """
    session, record = _session(local, execution_id, account)
    place = next((one for one in session["seats"] if one["id"] == seat), None)
    if place is None:
        raise OrchestrationCommandError(
            f"Team {session['team']['id']} has no seat {seat!r}: one of "
            + ", ".join(one["id"] for one in session["seats"])
            + "."
        )
    if session["state"] == "ended":
        raise OrchestrationCommandError(
            f"Team session {execution_id} ended: clone it to go on from it, then swap the clone's seat."
        )
    # On the platform the control plane decides: a run opened from a team
    # session (a clone's, an import's) carries its seats' sessions on its
    # root before any seat's task answers one, which this view does not read.
    if local and not place.get("session_uid"):
        raise OrchestrationCommandError(
            f"Seat {seat}'s session is not the run's: it kept none (a remote worker's session is its own); "
            "only a harness or a model seat is swapped."
        )
    if place.get("turn") == "running":
        raise OrchestrationCommandError(
            f"Seat {seat} is answering its task: swap it when the task is over, or interrupt it first."
        )
    if place.get("agent") == agent:
        raise OrchestrationCommandError(f"Seat {seat}'s session is bound to {agent} already.")
    if local:
        raise OrchestrationCommandError(
            f"Seat {seat}'s session is a self-hosted server's: its runner holds the agent's process, "
            "and a swap there is not built yet."
        )
    if not session.get("execution_state"):
        raise OrchestrationCommandError(
            f"Team session {execution_id} has no run yet: resume it (`agent-teams sessions resume`), "
            "then swap the run's seat."
        )
    # The swap itself runs where the seat's session is — the control plane
    # reaches the seat's runtime, or the record — through `executions.swap-seat`
    # (MH-25, decision V); the supervisor is told in the sentence.
    the_client = record.client
    url = f"{str(the_client.urls.ai_agents_url).rstrip('/')}{ORCHESTRATION}/executions/swap-seat"
    if account:
        url += f"?account_uid={account}"
    body = {
        "idempotencyKey": f"swap:{execution_id}:{seat}:{uuid.uuid4().hex[:12]}",
        "executionId": execution_id,
        "seat": seat,
        "agent": agent,
    }
    response = call(lambda: the_client._fetch(url, method="POST", json=body))
    if response.status_code >= 400:
        raise OrchestrationCommandError(
            f"Seat {seat} was not swapped ({response.status_code}): {_detail(response)}"
        )
    answer = response.json()
    if emit(answer, output):
        return
    where = "on its runtime" if answer.get("how") == "runtime" else "in the record"
    console.print(
        f"Seat {seat} swapped to {answer.get('toAgent') or agent} {where}"
        + (f" (session {answer['sessionUid']})" if answer.get("sessionUid") else "")
        + f": {answer.get('said') or 'no sentence answered'}"
        + (
            " The supervisor was told."
            if answer.get("steered")
            else " The supervisor waits on its members: it is told in its brief when it is asked."
            if answer.get("briefed")
            else " The supervisor was not told; steer it with `agent-teams steer`."
        ),
        markup=False,
        highlight=False,
    )


@sessions_app.command("clone")
@orchestration_command
def clone(
    execution_id: str = typer.Argument(..., help="The run to clone: its root execution."),
    title: Optional[str] = typer.Option(None, "--title", help="The clone's title."),
    seat: Optional[str] = typer.Option(
        None, "--seat", help="The one seat cloned up to --at; every seat whole otherwise."
    ),
    at_turn: Optional[int] = typer.Option(
        None, "--at", min=1, help="The turn the named seat's session is cut at."
    ),
    local: bool = local_option(),
    account: Optional[str] = account_option(),
    output: OutputFormat = output_option(),
) -> None:
    """A new team session, paused: each seat's session forked where it runs, no workspace forked."""
    if (seat is None) != (at_turn is None):
        raise OrchestrationCommandError(
            "`--seat` and `--at` go together: the seat, and the turn its session is cut at."
        )
    session, record = _session(local, execution_id, account)
    if seat is not None and all(one["id"] != seat for one in session["seats"]):
        raise OrchestrationCommandError(
            f"Team {session['team']['id']} has no seat {seat!r}: one of "
            + ", ".join(one["id"] for one in session["seats"])
            + "."
        )
    if seat is not None:
        place = next(one for one in session["seats"] if one["id"] == seat)
        if not place.get("session_uid"):
            raise OrchestrationCommandError(
                f"Seat {seat} kept no session: there is nothing to cut at turn {at_turn}."
            )
        if at_turn > int(place.get("turns") or 0):
            raise OrchestrationCommandError(
                f"Seat {seat}'s session has {place.get('turns') or 0} turns; there is no turn {at_turn} to clone it at."
            )
    new_execution = f"team-session-{uuid.uuid4().hex[:12]}"
    seats: list[dict[str, Any]] = []
    for place in session["seats"]:
        if not place.get("session_uid"):
            seats.append(
                {
                    "id": place["id"],
                    "session_uid": None,
                    "agent": place.get("agent"),
                    "harness": place.get("harness"),
                }
            )
            continue
        cut = at_turn if seat == place["id"] else None
        if local:
            seats.append(_clone_local_seat(record, place, cut, title))
        else:
            seats.append(_clone_platform_seat(record, place, cut, title))
    row = {
        "execution_id": new_execution,
        "team": dict(session["team"]),
        "owner": dict(session.get("owner") or {"uid": ""}),
        "state": "paused",
        "title": title or str(session.get("title") or ""),
        "seats": seats,
        "lineage": {"forked_from": {"execution_id": execution_id}, "imported_from": None},
        "started_at": _now(),
    }
    TeamSessionStore().put(row)
    if emit(row, output):
        return
    console.print(
        f"Cloned {execution_id} as {new_execution} (paused): "
        + ", ".join(f"{one['id']} → {one['session_uid'] or 'no session'}" for one in seats)
        + f". Resume it: agent-teams sessions resume {new_execution}",
        markup=False,
        highlight=False,
    )


def _clone_local_seat(
    record: LocalRecord, place: Mapping[str, Any], cut: int | None, title: str | None
) -> dict[str, Any]:
    """A seat's session copied in the file store under a new uid, whole or up to ``cut`` turns."""
    source = str(place["session_uid"])
    target = new_uid()
    copied = record.copy(source, target, up_to_turn=cut, title=title)
    return {
        "id": place["id"],
        "session_uid": target,
        "agent": place.get("agent"),
        "harness": place.get("harness"),
        "cloned_from": {"uid": source, "at_turn": copied.get("at_turn")},
    }


def _clone_platform_seat(
    record: PlatformSessions, place: Mapping[str, Any], cut: int | None, title: str | None
) -> dict[str, Any]:
    """A seat's session cloned where its agent runs: an open or paused one
    forked on its runtime; an ended one's kept conversation imported onto its
    agent there under a new uid. Whole, or up to ``cut`` turns."""
    seat = str(place["id"])
    uid = str(place["session_uid"])
    agent_uid = str(place.get("agent_uid") or "")
    runtime_uid = str(place.get("runtime_uid") or "")
    if not agent_uid:
        raise OrchestrationCommandError(
            f"Seat {seat}'s session {uid} is not listed on Datalayer (no agent holds it, and no "
            "conversation of it is kept): there is nothing to clone it from."
        )
    base = record.base(runtime_uid)
    if place.get("state") == "ended":
        if not base:
            raise OrchestrationCommandError(
                f"Seat {seat}'s session {place.get('address') or uid} ended, and runtime "
                f"{runtime_uid or '(none)'} that held its agent is not running: its conversation is "
                "kept, but there is no agent to import it onto. Relaunch the runtime, then clone again."
            )
        exported = record.kept_conversation(str(place["address"]))
        messages = list(exported.get("messages") or [])
        keep = len(messages) if cut is None else _cut(seat, messages, cut)
        details = dict(exported.get("details") or {})
        if title:
            details["title"] = title
        made = record.import_(base, agent_uid, {**exported, "messages": messages[:keep], "details": details})
        how = "imported"
        at_turn = cut or turns_of(messages)
    else:
        if not base:
            raise OrchestrationCommandError(
                f"Seat {seat}'s session {place.get('address') or uid} is on runtime "
                f"{runtime_uid or '(none)'}, which is not running: resume the runtime, then clone again."
            )
        at = None
        if cut is not None:
            at = _cut(seat, list(record.live_conversation(base, agent_uid, uid).get("messages") or []), cut)
        made = record.fork(base, agent_uid, uid, at=at, title=title)
        how = "forked"
        at_turn = cut or int(place.get("turns") or 0)
    return {
        "id": seat,
        "session_uid": str(made.get("session_uid") or ""),
        "address": str(made.get("address") or ""),
        "agent_uid": agent_uid,
        "runtime_uid": runtime_uid,
        "agent": place.get("agent"),
        "harness": place.get("harness"),
        "cloned_from": {"uid": uid, "address": str(place.get("address") or ""), "at_turn": at_turn, "how": how},
    }


def _cut(seat: str, messages: Sequence[Mapping[str, Any]], turn: int) -> int:
    """How many messages a seat's first ``turn`` turns are, or a refusal naming the turns it has."""
    keep = messages_up_to_turn(messages, turn)
    if keep is None:
        raise OrchestrationCommandError(
            f"Seat {seat}'s session has {turns_of(messages)} turns; there is no turn {turn} to clone it at."
        )
    return keep


@sessions_app.command("export")
@orchestration_command
def export(
    execution_id: str = typer.Argument(..., help="The run to export: its root execution."),
    out: Optional[Path] = typer.Option(
        None, "--out", help="The file; `<execution>.team-session.json` beside you otherwise."
    ),
    account: Optional[str] = account_option(),
    output: OutputFormat = output_option(),
) -> None:
    """The team, then each seat's conversation as its runtime exports it: one JSON file."""
    session, record = _session(False, execution_id, account)
    without = [one["id"] for one in session["seats"] if not one.get("session_uid")]
    if without:
        raise OrchestrationCommandError(
            f"Team session {execution_id} cannot be exported: its seat"
            + ("s " if len(without) > 1 else " ")
            + ", ".join(without)
            + " kept no session."
        )
    unlisted = [one["id"] for one in session["seats"] if not one.get("address")]
    if unlisted:
        raise OrchestrationCommandError(
            f"Team session {execution_id} cannot be exported: the session of its seat"
            + ("s " if len(unlisted) > 1 else " ")
            + ", ".join(unlisted)
            + " is not listed on Datalayer, open, paused or ended."
        )
    seats: list[dict[str, Any]] = []
    for place in session["seats"]:
        row = {
            "uid": place["session_uid"],
            "address": place["address"],
            "agent_uid": place.get("agent_uid"),
            "runtime_uid": place.get("runtime_uid"),
            "state": place.get("state"),
        }
        seats.append(
            {
                "id": str(place["id"]),
                "agent": str(place.get("agent") or ""),
                "session_uid": str(place["session_uid"]),
                "address": str(place["address"]),
                "conversation": record.conversation(row),
            }
        )
    document = {
        "format": FORMAT,
        "execution_id": str(session["execution_id"]),
        "team": {
            "id": str(session["team"]["id"]),
            "version": str(session["team"].get("version") or "0"),
        },
        "owner": {"uid": str((session.get("owner") or {}).get("uid") or "")},
        "state": check_state(str(session["state"])),
        "lineage": dict(session.get("lineage") or {"forked_from": None, "imported_from": None}),
        "exported_at": _now(),
        "seats": seats,
    }
    text = json.dumps(document, ensure_ascii=False, indent=1, default=str) + "\n"
    digest = "sha256:" + hashlib.sha256(text.encode("utf-8")).hexdigest()
    path = out or Path(f"{execution_id}.team-session.json")
    path.write_text(text, encoding="utf-8")
    messages = sum(len(one["conversation"].get("messages") or []) for one in seats)
    turns = sum(turns_of(one["conversation"].get("messages") or []) for one in seats)
    said = {"file": str(path), "seats": len(seats), "turns": turns, "messages": messages, "digest": digest}
    if emit(said, output):
        return
    console.print(
        f"Exported {len(seats)} seats, {turns} turns, {messages} messages → {path} ({digest}).",
        markup=False,
        highlight=False,
    )


def read_team_file(text: str) -> dict[str, Any]:
    """A team session file's document, or a refusal saying what it is instead."""
    try:
        document = json.loads(text)
    except ValueError:
        raise OrchestrationCommandError("The file is not JSON: a team session file is one JSON document.") from None
    if not isinstance(document, dict):
        raise OrchestrationCommandError("The file is not a team session's: it is not a JSON object.")
    if "session_uid" in document and "messages" in document:
        raise OrchestrationCommandError(
            "The file is one session's export, not a team session's: import it with `agent sessions import`."
        )
    if document.get("format") != FORMAT:
        raise OrchestrationCommandError(
            f"A team session file says its format, {FORMAT}; this file says {document.get('format')!r}."
        )
    seats = document.get("seats")
    if not isinstance(seats, list) or not seats:
        raise OrchestrationCommandError("The file names no seat: there is nothing to import.")
    for seat in seats:
        if not isinstance(seat, dict) or not seat.get("id") or not isinstance(seat.get("conversation"), dict):
            raise OrchestrationCommandError(
                "Each seat of a team session file names its id, its agent and its conversation; one does not."
            )
    return document


@sessions_app.command("import")
@orchestration_command
def import_session(
    file: Path = typer.Argument(
        ..., help="A team session file, as `agent-teams sessions export` writes one."
    ),
    runtime: str = typer.Option(
        ..., "--runtime", help="The running runtime whose agents the seats' conversations are imported onto."
    ),
    account: Optional[str] = account_option(),
    output: OutputFormat = output_option(),
) -> None:
    """A new team session, paused: the file's conversations imported as new sessions."""
    if not file.is_file():
        raise OrchestrationCommandError(f"There is no file {file}.")
    text = file.read_text(encoding="utf-8")
    document = read_team_file(text)
    team = _catalogue_team(str((document.get("team") or {}).get("id") or ""))
    known = {member.id for member in team.agents}
    for seat in document["seats"]:
        if seat["id"] not in known:
            raise OrchestrationCommandError(
                f"The file's seat {seat['id']!r} is not a seat of team {team.id}: one of "
                + ", ".join(sorted(known))
                + "."
            )
    record = PlatformSessions(client(), account)
    base = record.base(runtime)
    if not base:
        raise OrchestrationCommandError(
            f"Runtime {runtime} is not running: name a running runtime that serves the seats' agents."
        )
    agents = {str(seat["id"]): record.agent_on(base, str(seat.get("agent") or "")) for seat in document["seats"]}
    missing = [f"{seat['id']} ({seat.get('agent') or 'no agent'})" for seat in document["seats"] if not agents[str(seat["id"])]]
    if missing:
        raise OrchestrationCommandError(
            f"Runtime {runtime} serves no agent for the seat"
            + ("s " if len(missing) > 1 else " ")
            + ", ".join(missing)
            + ": name a runtime that serves them."
        )
    digest = "sha256:" + hashlib.sha256(text.encode("utf-8")).hexdigest()
    seats: list[dict[str, Any]] = []
    for seat in document["seats"]:
        agent_uid = agents[str(seat["id"])]
        made = record.import_(base, agent_uid, seat["conversation"])
        seats.append(
            {
                "id": seat["id"],
                "session_uid": str(made.get("session_uid") or ""),
                "address": str(made.get("address") or ""),
                "agent_uid": agent_uid,
                "runtime_uid": runtime,
                "agent": str(seat.get("agent") or ""),
                "harness": None,
                "imported_from": str(seat.get("address") or seat.get("session_uid") or ""),
            }
        )
    new_execution = f"team-session-{uuid.uuid4().hex[:12]}"
    row = {
        "execution_id": new_execution,
        "team": {"id": team.id, "version": str((document.get("team") or {}).get("version") or team.version or "0")},
        "owner": {"uid": ""},
        "state": "paused",
        "title": "",
        "seats": seats,
        "lineage": {
            "forked_from": None,
            "imported_from": {
                "digest": digest,
                "exported_at": str(document.get("exported_at") or ""),
                "execution_id": str(document.get("execution_id") or ""),
            },
        },
        "started_at": _now(),
    }
    TeamSessionStore().put(row)
    if emit(row, output):
        return
    console.print(
        f"Imported as {new_execution} (paused, {len(seats)} seats on runtime {runtime}). "
        f"Resume it: agent-teams sessions resume {new_execution}",
        markup=False,
        highlight=False,
    )


@sessions_app.command("end")
@orchestration_command
def end(
    execution_id: str = typer.Argument(..., help="The run to end: its root execution."),
    local: bool = local_option(),
    account: Optional[str] = account_option(),
    output: OutputFormat = output_option(),
) -> None:
    """End a run for good: its seats' sessions end with it."""
    session, record = _session(local, execution_id, account)
    if session["state"] == "ended":
        raise OrchestrationCommandError(f"Team session {execution_id} ended already.")
    if local or not session.get("execution_state"):
        store = TeamSessionStore()
        row = store.get(execution_id) or dict(session)
        row["state"] = "ended"
        store.put(row)
        if local:
            files = FileSessionStore()
            for seat in session["seats"]:
                if seat.get("session_uid") and seat.get("state") != "ended":
                    files.append(
                        str(seat["session_uid"]),
                        [
                            {
                                "kind": "ended",
                                "summary": "Ended with its run",
                                "payload": {"state": "ended", "by": "run"},
                            }
                        ],
                    )
        if emit({"execution_id": execution_id, "state": "ended"}, output):
            return
        console.print(
            f"Ended {execution_id} and its seats' sessions.", markup=False, highlight=False
        )
        return
    from datalayer_core.cli.commands.executions import keyed, show_receipt

    command = ExecutionsTerminate(
        idempotency_key=_PENDING_KEY,
        execution_id=execution_id,
        reason="Ended by its owner.",
        release_worker=True,
    )
    receipt = call(
        lambda: record.client.terminate_execution(keyed(command, None), account_uid=account)
    )
    show_receipt(
        receipt,
        output,
        delivered="Received, and the run is being ended: its seats' sessions end with it.",
        undelivered="Received; it has not been ended yet.",
    )


def register(app: typer.Typer) -> None:
    """Add the `sessions` group to the ``agent-teams`` application."""
    app.add_typer(sessions_app)


__all__ = [
    "EXECUTION_TO_SESSION",
    "LocalRecord",
    "PlatformSessions",
    "local_team_session",
    "platform_team_session",
    "register",
    "seat_row",
    "session_state_of",
    "sessions_app",
    "team_of",
]
