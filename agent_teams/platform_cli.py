# Copyright (c) 2025-2026 Datalayer, Inc.
#
# BSD 3-Clause License

"""The platform half of ``agent-teams``: catalogued teams, run on Datalayer.

A team's run is not a new kind of work on the orchestration control plane.
Starting one delegates a root execution to it — the call a benchmark's team
task makes (``activities_evals._team_chat``) and the team page's **Launch** —
and the control plane runs its supervisor and its seats as children of that
root. So every command here is a team-shaped front on what ``executions``
already does:

- ``list`` and ``show`` read the catalogue of team specs, which ships with
  agent-runtimes (``agent_runtimes.specs.teams``) — imported when asked for,
  because agent-runtimes depends on this package and not the other way round;
- ``start`` delegates a goal to a team, and can follow it;
- ``runs`` lists a team's root executions; ``status`` shows one run's tree,
  seat by seat;
- ``monitor``, ``steer``, ``pause``, ``resume``, ``cancel``, ``terminate`` and
  ``artifacts`` act on a run — its root, and through it the whole tree —
  through Datalayer core's own ``executions`` implementation, so the two never
  drift.

Needs Datalayer core (``pip install agent-teams[datalayer]``), which the
Datalayer CLI that hosts these commands always has. ``register`` adds them to
the ``agent-teams`` application (``agent_teams.cli``).
"""

from __future__ import annotations

from typing import Any, Callable, Optional

import typer
from datalayer_core.cli.commands import executions as core_executions
from datalayer_core.cli.commands.contents import OutputFormat
from datalayer_core.cli.commands.executions import keyed, show_receipt, stream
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
from datalayer_core.mixins.orchestration import Receipt
from datalayer_core.orchestration import (
    AgentBinding,
    AgentProtocol,
    Execution,
    ExecutionsDelegate,
    ExecutionsPause,
    ExecutionsResume,
    ExecutionsTerminate,
    Objective,
    Policy,
)
from rich.table import Table

#: Replaced by the key derived from the command before it is sent.
_PENDING_KEY = "pending"

_ENDED = {"completed", "failed", "cancelled", "terminated"}

#: A seat's agent id is `team:<team>/<seat>` (agent-runtimes' `seat_agent_id`).
TEAM_PREFIX = "team:"


def _catalogue() -> Any:
    """The catalogue of team specs, which ships with agent-runtimes."""
    try:
        from agent_runtimes.specs import teams
    except ImportError as error:
        raise OrchestrationCommandError(
            "The team catalogue ships with agent-runtimes: "
            "`pip install agent-runtimes` to list and show teams."
        ) from error
    return teams


# ---------------------------------------------------------------------------
# What the commands share
# ---------------------------------------------------------------------------


def the_team(team_id: str) -> Any:
    """The catalogued team, or a refusal that says how to find one."""
    team = _catalogue().get_team_spec(team_id)
    if team is None:
        raise OrchestrationCommandError(
            f"No team '{team_id}' is catalogued: `agent-teams list` lists them."
        )
    return team


def team_binding(team: Any) -> AgentBinding:
    """How a run of a team is delegated: to the team, which the control plane
    turns into its supervisor's root execution — the binding a benchmark's
    team task uses, so a run started here is the same kind of run."""
    return AgentBinding(agent_id=team.id, capability=team.id, protocol=AgentProtocol.DATALAYER)


def team_of(execution: Execution) -> str:
    """The team an execution belongs to, from its seat's agent id; empty for none."""
    agent_id = execution.agent.agent_id
    if not agent_id.startswith(TEAM_PREFIX):
        return ""
    return agent_id[len(TEAM_PREFIX) :].partition("/")[0]


def seat_words(execution: Execution) -> str:
    """A seat as a person reads it, e.g. "Benchmark Runner (runner)".

    The agent id itself when it names no catalogued seat.
    """
    try:
        from agent_runtimes.orchestration.teams import team_seat
    except ImportError:  # no catalogue: the agent id is all there is to say
        return execution.agent.agent_id
    seat = team_seat(execution.agent.agent_id)
    return f"{seat.name} ({seat.seat})" if seat is not None else execution.agent.agent_id


def _state(execution: Execution) -> str:
    return getattr(execution.status, "value", str(execution.status))


def _lifecycle(
    the_client: Any, method: str, operation: str, command: Any, account: Optional[str]
) -> Receipt:
    """Pause, resume or terminate through the client's own method.

    Core gained ``pause_execution``, ``resume_execution`` and
    ``terminate_execution`` after 1.2.9; with an older core the same command
    goes through the client's one route for every orchestration operation, so
    these commands work with whichever core is installed.
    """
    own: Optional[Callable[..., Receipt]] = getattr(the_client, method, None)
    if own is not None:
        return own(command, account_uid=account)
    # Only for a core older than the method: a private helper, imported where it is needed.
    from datalayer_core.mixins.orchestration import _receipt

    return _receipt(
        the_client._orchestration_call(operation, body=command.to_wire(), account_uid=account)
    )


# ---------------------------------------------------------------------------
# The catalogue
# ---------------------------------------------------------------------------


@orchestration_command
def list_teams(
    prefix: Optional[str] = typer.Option(
        None, "--prefix", help="Only the teams whose id starts with this."
    ),
    output: OutputFormat = output_option(),
) -> None:
    """The catalogued teams: id, name, how their seats run, and how many."""
    teams = _catalogue().list_team_specs(prefix)
    rows = [
        {
            "id": team.id,
            "name": team.name,
            "mode": team.execution_mode,
            "seats": len(team.agents),
            "enabled": team.enabled,
        }
        for team in teams
    ]
    if emit({"teams": rows}, output):
        return
    table = Table(title=f"{len(rows)} teams")
    for column in ("Id", "Name", "Mode", "Seats", "Enabled"):
        table.add_column(column)
    for row in rows:
        table.add_row(
            row["id"],
            row["name"],
            str(row["mode"]),
            str(row["seats"]),
            "yes" if row["enabled"] else "no",
        )
    console.print(table)


@orchestration_command
def show(
    team_id: str = typer.Argument(..., help="The team, as `agent-teams list` names it."),
    output: OutputFormat = output_option(),
) -> None:
    """A team: its supervisor, its seats in order, what each is for and waits on."""
    team = the_team(team_id)
    if emit(team.model_dump(mode="json"), output):
        return
    supervisor = team.supervisor.name if team.supervisor else "none"
    console.print(
        f"{team.name} ({team.id}) · {team.execution_mode} · supervisor: {supervisor}",
        markup=False,
        highlight=False,
    )
    if team.description:
        console.print(team.description.strip(), markup=False, highlight=False)
    table = Table()
    for column in ("Seat", "Name", "Role", "Waits on", "Goal"):
        table.add_column(column)
    for member in team.agents:
        table.add_row(
            member.id,
            member.name or member.id,
            member.role or "",
            ", ".join(member.depends_on or []),
            member.goal or "",
        )
    console.print(table)


# ---------------------------------------------------------------------------
# Runs
# ---------------------------------------------------------------------------


@orchestration_command
def start(
    team_id: str = typer.Argument(..., help="The team to start, as `agent-teams list` names it."),
    goal: str = typer.Option(..., "--goal", "-g", help="What the team is to do."),
    instructions: Optional[str] = typer.Option(
        None, "--instructions", help="Steering that applies from the start."
    ),
    criterion: Optional[list[str]] = typer.Option(
        None, "--criterion", help="An acceptance criterion; repeatable."
    ),
    deadline: Optional[str] = typer.Option(
        None, "--deadline", help="When the work must be over, as an RFC 3339 instant."
    ),
    idempotency_key: Optional[str] = typer.Option(
        None,
        "--idempotency-key",
        help=(
            "The key of this start; derived from what it asks when omitted, "
            "so running the same command again is the same run."
        ),
    ),
    watch_after: bool = typer.Option(
        False, "--watch", "-w", help="Then follow the whole team until it is over."
    ),
    account: Optional[str] = account_option(),
    output: OutputFormat = output_option(),
) -> None:
    """Start a team on a goal: one root execution, which its supervisor and seats work under."""
    team = the_team(team_id)
    the_client = client()
    command = call(
        lambda: ExecutionsDelegate(
            idempotency_key=_PENDING_KEY,
            agent=team_binding(team),
            objective=Objective(
                goal=goal,
                acceptance_criteria=criterion or [],
                instructions=instructions,
            ),
            policy=Policy(deadline=deadline),
        )
    )
    receipt: Receipt = call(
        lambda: the_client.delegate_execution(keyed(command, idempotency_key), account_uid=account)
    )
    show_receipt(
        receipt,
        output,
        delivered=f"Started {team.name}: the durable service took it.",
        undelivered=f"Received for {team.name}, and not dispatched yet.",
    )
    if watch_after:
        stream(
            the_client,
            receipt.execution.execution_id,
            children=True,
            from_sequence=None,
            last_event_id=None,
            account=account,
            output=output,
        )


@orchestration_command
def runs(
    team_id: Optional[str] = typer.Argument(
        None, help="Only this team's runs; every team's when omitted."
    ),
    active: bool = typer.Option(False, "--active", help="Only the runs that are not over."),
    limit: int = typer.Option(20, "--limit", "-n", min=1, help="The latest this many."),
    account: Optional[str] = account_option(),
    output: OutputFormat = output_option(),
) -> None:
    """A team's runs, latest first: each root execution, its state and when it started."""
    if team_id:
        the_team(team_id)
    listed = call(lambda: client().list_executions(account_uid=account))
    roots = [
        execution
        for execution in listed
        if execution.depth == 0
        and team_of(execution)
        and (not team_id or team_of(execution) == team_id)
    ]
    if active:
        roots = [execution for execution in roots if _state(execution) not in _ENDED]
    roots = sorted(roots, key=lambda execution: str(execution.created_at), reverse=True)[:limit]
    rows = [
        {
            "executionId": execution.execution_id,
            "team": team_of(execution),
            "status": _state(execution),
            "goal": execution.objective.goal,
            "createdAt": str(execution.created_at),
        }
        for execution in roots
    ]
    if emit({"runs": rows}, output):
        return
    table = Table(title=f"{len(rows)} team runs")
    for column in ("Execution", "Team", "Status", "Started", "Goal"):
        table.add_column(column, overflow="fold")
    for row in rows:
        table.add_row(
            row["executionId"],
            row["team"],
            row["status"],
            row["createdAt"][:19],
            row["goal"][:80],
        )
    console.print(table)


@orchestration_command
def status(
    execution_id: str = typer.Argument(
        ..., help="The run: its root execution, as `agent-teams runs` lists it."
    ),
    account: Optional[str] = account_option(),
    output: OutputFormat = output_option(),
) -> None:
    """One run of a team, seat by seat: who was asked, in what order, and how each stands."""
    the_client = client()
    root = call(lambda: the_client.get_execution(execution_id, account_uid=account)).execution
    tree = call(
        lambda: the_client.list_executions(
            root_execution_id=root.root_execution_id, account_uid=account
        )
    )
    tree = sorted(tree, key=lambda execution: (execution.depth, str(execution.created_at)))
    rows = [
        {
            "executionId": execution.execution_id,
            "seat": seat_words(execution),
            "depth": execution.depth,
            "status": _state(execution),
            "attempts": execution.attempt_count,
            "createdAt": str(execution.created_at),
            "updatedAt": str(execution.updated_at),
            "error": execution.error.message if execution.error else "",
        }
        for execution in tree
    ]
    # The run as a team session (MH-22): each seat's session line, read from
    # the session API by the uid the seat's execution carries (MH-P05).
    session: dict[str, Any] | None = None
    if team_of(root) and root.depth == 0:
        from agent_teams.sessions_commands import PlatformSessions, platform_team_session

        session = platform_team_session(the_client, root, tree, PlatformSessions(the_client, account), account)
        by_seat = {seat["id"]: seat for seat in session["seats"]}
        for row in rows:
            seat_id = row["executionId"] and next(
                (one.agent.agent_id.rpartition("/")[2] for one in tree if one.execution_id == row["executionId"]),
                "",
            )
            found = by_seat.get(seat_id)
            row["session"] = (
                {"uid": found["session_uid"], "state": found["state"], "agent": found["agent"], "turns": found["turns"]}
                if found and found.get("session_uid")
                else None
            )
    if emit(
        {"root": root.execution_id, "team": team_of(root), "executions": rows, "session": session}, output
    ):
        return
    ended = sum(1 for row in rows if row["status"] in _ENDED)
    console.print(
        f"{team_of(root) or 'Not a team run'} · {root.execution_id} · {_state(root)} · "
        f"{ended} of {len(rows)} executions over"
        + (f" · team session {session['state']}" if session else ""),
        markup=False,
        highlight=False,
    )
    table = Table()
    for column in ("Seat", "Status", "Attempts", "Updated", "Execution", "Session", "Error"):
        table.add_column(column, overflow="fold")
    for row in rows:
        kept = row.get("session")
        table.add_row(
            ("  " * row["depth"]) + row["seat"],
            row["status"],
            str(row["attempts"]),
            row["updatedAt"][:19],
            row["executionId"],
            f"{kept['uid']} {kept['state']} {kept['agent']} {kept['turns']} turns" if kept else "",
            row["error"],
        )
    console.print(table)


@orchestration_command
def pause(
    execution_id: str = typer.Argument(..., help="The run to pause: its root execution."),
    reason: Optional[str] = typer.Option(None, "--reason", help="Why, kept on the run."),
    idempotency_key: Optional[str] = typer.Option(
        None, "--idempotency-key", help="The key of this pause; derived when omitted."
    ),
    account: Optional[str] = account_option(),
    output: OutputFormat = output_option(),
) -> None:
    """Ask a run to stop at its next checkpoint.

    Ask a run to stop at its next checkpoint; nothing it did is lost.
    """
    command = call(
        lambda: ExecutionsPause(
            idempotency_key=_PENDING_KEY, execution_id=execution_id, reason=reason
        )
    )
    receipt = call(
        lambda: _lifecycle(
            client(),
            "pause_execution",
            "executions.pause",
            keyed(command, idempotency_key),
            account,
        )
    )
    show_receipt(
        receipt,
        output,
        delivered="Received, and the team was asked to pause.",
        undelivered="Received; the team was not asked yet.",
    )


@orchestration_command
def resume(
    execution_id: str = typer.Argument(..., help="The paused run: its root execution."),
    checkpoint: Optional[str] = typer.Option(
        None,
        "--checkpoint",
        help="The checkpoint to go on from; where it paused when omitted.",
    ),
    idempotency_key: Optional[str] = typer.Option(
        None, "--idempotency-key", help="The key of this resume; derived when omitted."
    ),
    account: Optional[str] = account_option(),
    output: OutputFormat = output_option(),
) -> None:
    """Let a paused run go on."""
    command = call(
        lambda: ExecutionsResume(
            idempotency_key=_PENDING_KEY,
            execution_id=execution_id,
            checkpoint_id=checkpoint,
        )
    )
    receipt = call(
        lambda: _lifecycle(
            client(),
            "resume_execution",
            "executions.resume",
            keyed(command, idempotency_key),
            account,
        )
    )
    show_receipt(
        receipt,
        output,
        delivered="Received, and the team goes on.",
        undelivered="Received; it has not gone on yet.",
    )


@orchestration_command
def terminate(
    execution_id: str = typer.Argument(..., help="The run to end: its root execution."),
    reason: Optional[str] = typer.Option(None, "--reason", help="Why, kept on the run."),
    release_worker: bool = typer.Option(
        True,
        "--release-worker/--keep-worker",
        help="Release its workers too, where that is permitted.",
    ),
    idempotency_key: Optional[str] = typer.Option(
        None,
        "--idempotency-key",
        help="The key of this terminate; derived when omitted.",
    ),
    account: Optional[str] = account_option(),
    output: OutputFormat = output_option(),
) -> None:
    """End a run for good and release its workers.

    End a run for good and release its workers; `cancel` stops it and keeps them.
    """
    command = call(
        lambda: ExecutionsTerminate(
            idempotency_key=_PENDING_KEY,
            execution_id=execution_id,
            reason=reason,
            release_worker=release_worker,
        )
    )
    receipt = call(
        lambda: _lifecycle(
            client(),
            "terminate_execution",
            "executions.terminate",
            keyed(command, idempotency_key),
            account,
        )
    )
    show_receipt(
        receipt,
        output,
        delivered="Received, and the team's run is being ended.",
        undelivered="Received; it has not been ended yet.",
    )


def register(app: typer.Typer) -> None:
    """Add the platform commands to the ``agent-teams`` application."""
    app.command("list")(list_teams)
    app.command("show")(show)
    app.command("start")(start)
    app.command("runs")(runs)
    app.command("status")(status)
    app.command("pause")(pause)
    app.command("resume")(resume)
    app.command("terminate")(terminate)
    # Following, steering, cancelling and collecting a run are what `executions`
    # already does to its root and, through it, the whole tree: the same
    # functions, under the words a team's run is spoken of in.
    app.command(
        "monitor",
        help="Follow a run: every event of the team's tree, until every execution in it is over.",
    )(core_executions.watch)
    app.command("steer", help="Add instructions to a run while the team works.")(
        core_executions.steer
    )
    app.command(
        "cancel", help="Stop a run and, by default, every seat under it, keeping its history."
    )(core_executions.cancel)
    app.command(
        "artifacts",
        help="What a run produced: the artifacts of its root and, by default, of every seat.",
    )(core_executions.artifacts)
    # The landing's demo team, deployed under the person's account.
    from agent_teams.demo_cli import register as register_demo

    register_demo(app)
    # A team run as a session: `agent-teams sessions …` (MH-41).
    from agent_teams.sessions_commands import register as register_sessions

    register_sessions(app)


__all__ = ["register"]
