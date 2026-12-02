# Copyright (c) 2025-2026 Datalayer, Inc.
#
# BSD 3-Clause License

"""`agent-teams sessions …`: a team run as a session (MH-22, MH-41, MH-24, MH-25, MH-39, MH-40).

Against a fake control plane, Runtimes, ai-agents and one runtime: a run of
the `coding-agents` team with its two seats, each seat's session read by the
uid its execution's attempt carries — the coder's open or paused on runtime
`rt-1` (the Operator's, through Runtimes), the reviewer's ended (the
conversation ai-agents keeps) unless its seat runs; the run's state mapped
from the execution's, any other word refused; one test per verb and one per
refusal sentence; `sessions list --team coding-agents` shows the run. A clone
forks a live seat session on its runtime and imports an ended one's kept
conversation onto its agent there.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from datalayer_core.cli.commands.orchestration_common import OrchestrationCommandError
from datalayer_core.orchestration import (
    AgentBinding,
    AgentProtocol,
    Attempt,
    Execution,
    ExecutionState,
    Objective,
)
from typer.testing import CliRunner

pytest.importorskip("datalayer_core", reason="the platform commands need agent-teams[datalayer]")
pytest.importorskip("agent_runtimes.specs.teams", reason="the team catalogue ships with agent-runtimes")

from agent_teams import platform_cli, sessions_commands
from agent_teams.cli import app
from agent_teams.sessions import FileSessionStore, TeamSessionStore
from agent_teams.sessions_commands import (
    EXECUTION_TO_SESSION,
    session_state_of,
)

runner = CliRunner(env={"NO_COLOR": "1", "TERM": "dumb", "COLUMNS": "220", "_TYPER_STANDARD_TRACEBACK": "1"})
NOW = "2026-10-21T10:07:03Z"
TEAM = "coding-agents"
ROOT = "exec_team"


def plain(text: str) -> str:
    return re.sub(r"\x1b\[[0-9;]*m", "", text)


def an_execution(execution_id: str, agent_id: str, *, parent: str | None = None, root: str = ROOT, depth: int = 0, state: ExecutionState = ExecutionState.COMPLETED, created: str = NOW) -> Execution:
    return Execution(
        execution_id=execution_id,
        parent_execution_id=parent,
        root_execution_id=root,
        depth=depth,
        status=state,
        agent=AgentBinding(agent_id=agent_id, capability="c", protocol=AgentProtocol.A2A),
        objective=Objective(goal="Add a test, then review it"),
        created_at=created,
        updated_at=created,
    )


def an_attempt(execution_id: str, session_id: str | None) -> Attempt:
    return Attempt(
        attempt_id=f"att-{execution_id}",
        execution_id=execution_id,
        number=1,
        state=ExecutionState.COMPLETED,
        agent_id=f"team:{TEAM}/{execution_id.rpartition('_')[2]}",
        protocol=AgentProtocol.A2A,
        session_id=session_id,
        protocol_task_id="task-1",
        started_at=NOW,
    )


CODER_AGENT = "01JAGENTCODER0000000000000"
REVIEWER_AGENT = "01JAGENTREVIEWER0000000000"
RUNTIME = "rt-1"
BASE = f"https://r1.test/agent-runtimes/pool/{RUNTIME}"


def _messages(turns: int) -> list[dict[str, Any]]:
    """An export's messages, Pydantic AI's JSON: one asked request and one answer per turn."""
    messages: list[dict[str, Any]] = []
    for n in range(1, turns + 1):
        messages.append({"kind": "request", "parts": [{"part_kind": "user-prompt", "content": f"Ask {n}"}]})
        messages.append({"kind": "response", "parts": [{"part_kind": "text", "content": f"Answer {n}"}]})
    return messages


def _export(agent_uid: str, uid: str, turns: int) -> dict[str, Any]:
    return {
        "address": f"{agent_uid}:{uid}", "agent_uid": agent_uid, "session_uid": uid,
        "details": {"scope": "ada", "title": "Add a test", "locality": "cloud", "state": "open"},
        "revision": 1, "messages": _messages(turns), "usage": {},
    }


def _operator_session(uid: str, agent_uid: str, *, agent: str, turns: int, state: str) -> dict[str, Any]:
    """An AgentSession as the Operator answers it through Runtimes."""
    return {
        "session_uid": uid, "agent_uid": agent_uid, "address": f"{agent_uid}:{uid}",
        "owner": {"userUid": "ada"}, "runs": {"agentSpecId": agent}, "opened_by": "ada",
        "placement": {"engine": "datalayer", "runtimeUid": RUNTIME}, "state": state,
        "runtime_uid": RUNTIME, "title": "Add a test", "turns": turns, "usage": {},
    }


def _entries(uid: str, turns: int) -> list[dict[str, Any]]:
    entries = [{"kind": "session", "at": NOW, "summary": "started", "payload": {"app": f"team-{TEAM}", "state": "open", "agent": "a", "harness": "claude-code"}}]
    for n in range(1, turns + 1):
        entries.append({"kind": "tool_call", "at": NOW, "summary": "edit", "payload": {"tool": "edit", "arguments": {"Authorization": "Bearer sk-secret-1"}}})
        entries.append({"kind": "turn", "at": NOW, "summary": f"Turn {n}", "payload": {"asked": f"Ask {n}", "answered": f"Answer {n}"}})
    return entries


class Response:
    def __init__(self, status: int, body: Any) -> None:
        self.status_code = status
        self._body = body
        self.text = json.dumps(body)

    def json(self) -> Any:
        return self._body


class World:
    """A control plane with one coding-agents run, and the record of its seats' sessions."""

    def __init__(self, *, root_state: ExecutionState = ExecutionState.COMPLETED, reviewer_state: ExecutionState = ExecutionState.COMPLETED, reviewer_session: str | None = "sess-reviewer") -> None:
        self.executions = [
            an_execution(ROOT, f"team:{TEAM}/supervisor", state=root_state),
            an_execution("exec_coder", f"team:{TEAM}/coder", parent=ROOT, depth=1),
            an_execution("exec_reviewer", f"team:{TEAM}/reviewer", parent=ROOT, depth=1, state=reviewer_state, created="2026-10-21T10:08:00Z"),
            an_execution("exec_other", "jupyter-data-analyst", root="exec_other"),
        ]
        self.attempts = {"exec_coder": [an_attempt("exec_coder", "sess-coder")], "exec_reviewer": [an_attempt("exec_reviewer", reviewer_session)]}
        # Open and paused sessions, the Operator's (through Runtimes); ended ones, ai-agents' kept conversations.
        self.live = {"sess-coder": _operator_session("sess-coder", CODER_AGENT, agent="shield-mvp-claude-code", turns=2, state="paused")}
        self.ended: dict[str, dict[str, Any]] = {}
        if reviewer_state is ExecutionState.RUNNING:
            self.live["sess-reviewer"] = _operator_session("sess-reviewer", REVIEWER_AGENT, agent="shield-mvp-codex", turns=1, state="open")
        else:
            self.ended["sess-reviewer"] = {
                "uid": "sess-reviewer", "session_uid": "sess-reviewer", "address": f"{REVIEWER_AGENT}:sess-reviewer",
                "agent_uid": REVIEWER_AGENT, "state": "ended", "agent": "shield-mvp-codex", "agent_spec_id": "shield-mvp-codex",
                "title": "Review it", "turns": 1, "runtime_uid": RUNTIME,
            }
        # What the runtime holds: each agent's sessions' exports.
        self.conversations = {
            f"{CODER_AGENT}:sess-coder": _export(CODER_AGENT, "sess-coder", 2),
            f"{REVIEWER_AGENT}:sess-reviewer": _export(REVIEWER_AGENT, "sess-reviewer", 1),
        }
        self.running = {RUNTIME}
        self.runtime_agents = [
            {"id": "shield-mvp-claude-code", "agent_uid": CODER_AGENT},
            {"id": "shield-mvp-codex", "agent_uid": REVIEWER_AGENT},
        ]
        self.recorded: dict[str, Any] = {"forked": [], "imported": [], "resumed": [], "terminated": [], "steered": []}
        self.urls = SimpleNamespace(ai_agents_url="https://ai-agents.test", runtimes_url="https://runtimes.test")
        self.minted = 0

    def get_profile(self) -> Any:
        return SimpleNamespace(uid="ada")

    # -- the control plane --
    def list_executions(self, *, root_execution_id: str | None = None, account_uid: str | None = None, **_: Any) -> list[Execution]:
        return [one for one in self.executions if not root_execution_id or one.root_execution_id == root_execution_id]

    def get_execution(self, execution_id: str, *, account_uid: str | None = None) -> Any:
        execution = next(one for one in self.executions if one.execution_id == execution_id)
        return SimpleNamespace(execution=execution, attempts=self.attempts.get(execution_id, []), acknowledgements=[])

    def _receipt(self, kind: str, command: Any) -> Any:
        self.recorded[kind].append(command)
        root = self.executions[0]
        return SimpleNamespace(execution=root, delivered=True, detail=None, to_wire=lambda: {"execution": root.to_wire(), "delivered": True})

    def resume_execution(self, command: Any, *, account_uid: str | None = None) -> Any:
        return self._receipt("resumed", command)

    def terminate_execution(self, command: Any, *, account_uid: str | None = None) -> Any:
        return self._receipt("terminated", command)

    def steer_execution(self, command: Any, *, account_uid: str | None = None) -> Any:
        return self._receipt("steered", command)

    # -- Runtimes, ai-agents and the runtime --
    def _fetch(self, url: str, *, method: str = "GET", json: Any = None) -> Response:
        if url.startswith("https://runtimes.test"):
            return self._runtimes(url[len("https://runtimes.test"):], method)
        if url.startswith(BASE):
            return self._runtime(url[len(BASE):], method, json)
        path = url.split("/api/ai-agents/v1", 1)[1]
        if method == "POST" and path.startswith("/orchestration/executions/from-session"):
            self.recorded.setdefault("from_session", []).append(dict(json))
            if json["team"] != TEAM:
                return Response(404, {"detail": {"code": "not_found", "message": f"No team '{json['team']}' in the catalogue."}})
            root = an_execution("exec_new_run", f"team:{TEAM}/supervisor", state=ExecutionState.CREATED, root="exec_new_run")
            return Response(202, {"success": True, "execution": root.to_wire(), "acknowledgement": {"kind": "received"}, "dispatched": True, "detail": None})
        if method == "POST" and path.startswith("/orchestration/executions/swap-seat"):
            self.recorded.setdefault("swapped", []).append(dict(json))
            return Response(200, {
                "success": True, "executionId": json["executionId"], "seat": json["seat"], "sessionUid": "sess-coder",
                "fromAgent": "shield-mvp-claude-code", "toAgent": json["agent"], "atTurn": 2, "how": "record",
                "said": "This conversation was with Claude Code until turn 2; from here it is with Codex.", "steered": True,
            })
        if method == "GET" and path.startswith("/agents/sessions?"):
            assert "state=ended" in path and "opened_by=ada" in path
            return Response(200, {"success": True, "sessions": list(self.ended.values())})
        if method == "GET" and path.startswith("/agents/sessions/") and path.endswith("/conversation"):
            address = path[len("/agents/sessions/"):-len("/conversation")]
            if not any(one["address"] == address for one in self.ended.values()):
                return Response(404, {"detail": f"No conversation of yours is kept at {address}."})
            return Response(200, {"success": True, "conversation": {"address": address, "state": "ended", "conversation": self.conversations[address]}})
        return Response(404, {"detail": f"No route {method} {path}"})

    def _runtimes(self, path: str, method: str) -> Response:
        if method == "GET" and path.startswith("/api/runtimes/v1/sessions/"):
            uid = path.rpartition("/")[2]
            if uid not in self.live:
                return Response(404, {"detail": f"You have no session {uid}."})
            return Response(200, {"success": True, "session": self.live[uid]})
        if method == "GET" and path.startswith("/api/runtimes/v1/runtimes/"):
            uid = path.rpartition("/")[2]
            if uid not in self.running:
                return Response(404, {"success": False, "message": f"No runtime {uid}."})
            return Response(200, {"success": True, "runtime": {"uid": uid, "ingress": f"https://r1.test/jupyter/server/pool/{uid}"}})
        return Response(404, {"detail": f"No route {method} {path}"})

    def _runtime(self, path: str, method: str, body: Any) -> Response:
        if method == "GET" and path == "/api/v1/runtime-agents":
            return Response(200, {"agents": self.runtime_agents})
        parts = path.split("/")  # ['', 'api', 'v1', 'agents', agent, 'sessions', session, verb?]
        agent_uid, session_uid, verb = parts[4], parts[6], (parts[7] if len(parts) > 7 else "")
        address = f"{agent_uid}:{session_uid}"
        if method == "GET" and verb == "conversation":
            return Response(200, self.conversations[address])
        if method == "POST" and verb == "fork":
            if address not in self.conversations:
                return Response(404, {"detail": f"No session {address} is kept here."})
            self.minted += 1
            new = f"01JFORKED{self.minted:017d}"
            source = self.conversations[address]
            keep = body.get("at")
            messages = source["messages"] if keep is None else source["messages"][:keep]
            self.conversations[f"{agent_uid}:{new}"] = {**source, "session_uid": new, "address": f"{agent_uid}:{new}", "messages": messages}
            self.recorded["forked"].append({"address": address, **body})
            return Response(201, {"address": f"{agent_uid}:{new}", "agent_uid": agent_uid, "session_uid": new, "title": body.get("title") or "", "state": "open", "turns": len(messages) // 2, "forked_from": session_uid})
        if method == "PUT" and verb == "conversation":
            assert body["session_uid"] == session_uid
            if address in self.conversations:
                return Response(409, {"detail": f"Session {address} is kept here already."})
            self.conversations[address] = dict(body)
            self.recorded["imported"].append({"address": address, **body})
            return Response(201, {"address": address, "agent_uid": agent_uid, "session_uid": session_uid, "title": (body.get("details") or {}).get("title") or "", "state": "open", "turns": len(body["messages"]) // 2})
        return Response(404, {"detail": f"No route {method} {path}"})


@pytest.fixture
def world(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> World:
    made = World()
    monkeypatch.setattr(sessions_commands, "client", lambda: made)
    monkeypatch.setattr(platform_cli, "client", lambda: made)
    monkeypatch.setenv("AGENT_RUNTIMES_SESSIONS_PATH", str(tmp_path / "sessions"))
    monkeypatch.setenv("AGENT_TEAMS_SESSIONS_PATH", str(tmp_path / "teams"))
    monkeypatch.chdir(tmp_path)
    return made


def invoke(*args: str) -> Any:
    return runner.invoke(app, ["sessions", *args])


# --- the shape (MH-22) -------------------------------------------------------------------


def test_each_execution_state_maps_to_a_session_state_and_an_unknown_one_is_refused() -> None:
    assert {word: session_state_of(word) for word in EXECUTION_TO_SESSION} == {
        "created": "open", "assigned": "open", "running": "open", "waiting": "open", "retrying": "open",
        "paused": "paused", "completed": "ended", "failed": "ended", "cancelled": "ended", "terminated": "ended",
    }
    assert session_state_of(ExecutionState.RUNNING) == "open"
    with pytest.raises(OrchestrationCommandError, match="There is no execution state 'stopped' to read a team session's state from"):
        session_state_of("stopped")


def test_a_run_with_two_seats_is_described_in_both_shapes(world: World) -> None:
    shown = json.loads(plain(invoke("show", ROOT, "-o", "json").stdout))
    assert shown["execution_id"] == ROOT and shown["team"] == {"id": TEAM, "version": "0.0.1"}
    assert shown["state"] == "ended" and shown["execution_state"] == "completed" and shown["owner"] == {"uid": "ada"}
    assert [seat["id"] for seat in shown["seats"]] == ["coder", "reviewer"]
    coder, reviewer = shown["seats"]
    assert (coder["session_uid"], coder["state"], coder["agent"], coder["turns"]) == ("sess-coder", "paused", "shield-mvp-claude-code", 2)
    assert (coder["address"], coder["runtime_uid"]) == (f"{CODER_AGENT}:sess-coder", RUNTIME)
    # The reviewer's session ended: no runtime holds it, ai-agents keeps its conversation.
    assert (reviewer["session_uid"], reviewer["state"], reviewer["agent"], reviewer["turns"]) == ("sess-reviewer", "ended", "shield-mvp-codex", 1)
    assert reviewer["address"] == f"{REVIEWER_AGENT}:sess-reviewer"
    # `agent-teams status` gains each seat's session line, the same facts.
    status = json.loads(plain(runner.invoke(app, ["status", ROOT, "-o", "json"]).stdout))
    assert status["session"]["seats"] == shown["seats"]
    rows = {row["executionId"]: row for row in status["executions"]}
    assert rows["exec_coder"]["session"] == {"uid": "sess-coder", "state": "paused", "agent": "shield-mvp-claude-code", "turns": 2}
    assert rows[ROOT]["session"] is None
    text = plain(runner.invoke(app, ["status", ROOT]).stdout)
    assert "sess-coder paused shield-mvp-claude-code 2 turns" in text and "team session ended" in text


def test_the_list_shows_the_drills_run_by_team(world: World) -> None:
    listed = json.loads(plain(invoke("list", "--team", TEAM, "--all", "-o", "json").stdout))["sessions"]
    assert [one["execution_id"] for one in listed] == [ROOT]
    assert listed[0]["seats"][0]["session_uid"] == "sess-coder"
    assert json.loads(plain(invoke("list", "--team", TEAM, "-o", "json").stdout))["sessions"] == []  # ended, without --all
    text = plain(invoke("list", "--all").stdout)
    assert ROOT in text and "coder: sess-coder paused shield-mvp-claude-code 2 turns" in text


def test_a_run_that_is_not_a_teams_is_refused(world: World) -> None:
    result = invoke("show", "exec_other")
    assert result.exit_code != 0 and "is not a team run" in plain(result.output)


# --- resume, end, swap (MH-24, MH-25, MH-41) ---------------------------------------------


def test_resume_lets_a_paused_run_go_on_and_refuses_an_ended_one(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    ended = invoke("resume", ROOT)
    assert ended.exit_code != 0
    assert f"Team session {ROOT} ended; an ended run is not resumed — clone it to go on from it" in plain(ended.output)
    # The command that goes on from it, whole: the run it clones is named.
    said = " ".join(plain(ended.output).split())
    assert f"agent-teams sessions clone {ROOT}" in said
    assert world.recorded["resumed"] == []
    paused = World(root_state=ExecutionState.PAUSED)
    monkeypatch.setattr(sessions_commands, "client", lambda: paused)
    monkeypatch.setattr(platform_cli, "client", lambda: paused)
    result = invoke("resume", ROOT)
    assert result.exit_code == 0, result.output
    assert "each seat's session with it" in plain(result.output)
    [command] = paused.recorded["resumed"]
    assert command.execution_id == ROOT


def test_end_terminates_the_run_so_its_seats_sessions_end_with_it(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    live = World(root_state=ExecutionState.RUNNING, reviewer_state=ExecutionState.RUNNING)
    monkeypatch.setattr(sessions_commands, "client", lambda: live)
    result = invoke("end", ROOT)
    assert result.exit_code == 0, result.output
    assert "its seats' sessions end with it" in plain(result.output)
    [command] = live.recorded["terminated"]
    assert command.execution_id == ROOT and command.release_worker is True
    monkeypatch.setattr(sessions_commands, "client", lambda: world)
    already = invoke("end", ROOT)  # the world's own run has ended
    assert already.exit_code != 0 and f"Team session {ROOT} ended already." in plain(already.output)


def test_swap_refuses_a_running_seat_a_seat_without_a_session_and_an_unknown_seat(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    live = World(root_state=ExecutionState.RUNNING, reviewer_state=ExecutionState.RUNNING)
    monkeypatch.setattr(sessions_commands, "client", lambda: live)
    running = invoke("swap", ROOT, "--seat", "reviewer", "--agent", "shield-mvp-claude-code")
    assert running.exit_code != 0
    assert "Seat reviewer is answering its task: swap it when the task is over, or interrupt it first." in plain(running.output)
    nobody = World(root_state=ExecutionState.RUNNING, reviewer_session=None)
    monkeypatch.setattr(sessions_commands, "client", lambda: nobody)
    # A seat this view sees no session for is the control plane's to judge
    # (a run opened from a team session carries its seats' sessions on its
    # root): asked, never refused here.
    asked_anyway = invoke("swap", ROOT, "--seat", "reviewer", "--agent", "shield-mvp-claude-code")
    assert asked_anyway.exit_code == 0, asked_anyway.output
    nobody.recorded["swapped"].clear()
    unknown = invoke("swap", ROOT, "--seat", "tester", "--agent", "x")
    assert unknown.exit_code != 0 and "has no seat 'tester': one of coder, reviewer" in plain(unknown.output)
    same = invoke("swap", ROOT, "--seat", "coder", "--agent", "shield-mvp-claude-code")
    assert same.exit_code != 0 and "is bound to shield-mvp-claude-code already" in plain(same.output)
    # The swap itself is the control plane's `executions.swap-seat` (decision V): asked, and its answer said.
    swapped = invoke("swap", ROOT, "--seat", "coder", "--agent", "shield-mvp-codex")
    assert swapped.exit_code == 0, swapped.output
    assert "Seat coder swapped to shield-mvp-codex in the record (session sess-coder): This conversation was with Claude Code until turn 2" in plain(swapped.output)
    assert "The supervisor was told." in plain(swapped.output)
    [asked] = nobody.recorded["swapped"]
    assert (asked["executionId"], asked["seat"], asked["agent"]) == (ROOT, "coder", "shield-mvp-codex") and asked["idempotencyKey"].startswith(f"swap:{ROOT}:coder:")


# --- clone (MH-40) -------------------------------------------------------------------------


def test_clone_forks_a_live_seat_session_and_imports_an_ended_ones_conversation(world: World) -> None:
    result = invoke("clone", ROOT, "--title", "Before the review", "-o", "json")
    assert result.exit_code == 0, result.output
    row = json.loads(plain(result.stdout))
    assert row["state"] == "paused" and row["lineage"] == {"forked_from": {"execution_id": ROOT}, "imported_from": None}
    assert row["title"] == "Before the review" and row["execution_id"].startswith("team-session-")
    coder, reviewer = row["seats"]
    # The coder's paused session forked on its runtime, whole, titled.
    assert world.recorded["forked"] == [{"address": f"{CODER_AGENT}:sess-coder", "title": "Before the review"}]
    assert coder["cloned_from"] == {"uid": "sess-coder", "address": f"{CODER_AGENT}:sess-coder", "at_turn": 2, "how": "forked"}
    assert coder["address"] == f"{CODER_AGENT}:{coder['session_uid']}" and coder["runtime_uid"] == RUNTIME
    assert len(world.conversations[coder["address"]]["messages"]) == 4
    # The reviewer's ended session: its kept conversation imported onto its agent on the runtime, under a new uid.
    [imported] = world.recorded["imported"]
    assert imported["address"] == reviewer["address"] == f"{REVIEWER_AGENT}:{reviewer['session_uid']}"
    assert reviewer["session_uid"] != "sess-reviewer" and len(imported["messages"]) == 2
    assert imported["details"]["title"] == "Before the review"
    assert reviewer["cloned_from"] == {"uid": "sess-reviewer", "address": f"{REVIEWER_AGENT}:sess-reviewer", "at_turn": 1, "how": "imported"}
    # Kept where the run is not: the team session's file, listed and shown; the sources untouched.
    assert TeamSessionStore().get(row["execution_id"])["seats"][0]["session_uid"] == coder["session_uid"]
    assert len(world.conversations[f"{CODER_AGENT}:sess-coder"]["messages"]) == 4
    shown = json.loads(plain(invoke("show", row["execution_id"], "-o", "json").stdout))
    assert [one["session_uid"] for one in shown["seats"]] == [coder["session_uid"], reviewer["session_uid"]]
    assert shown["seats"][0]["agent"] == "shield-mvp-claude-code"
    # Resumed: a new root carrying the forked sessions, through `executions.from-session`.
    resumed = invoke("resume", row["execution_id"])
    assert resumed.exit_code == 0, resumed.output
    [asked] = world.recorded["from_session"]
    assert asked["sessions"] == {"coder": coder["session_uid"], "reviewer": reviewer["session_uid"]}


def test_clone_cuts_one_seat_at_a_turn_and_refuses_a_turn_it_lacks(world: World) -> None:
    result = invoke("clone", ROOT, "--seat", "coder", "--at", "1", "-o", "json")
    assert result.exit_code == 0, result.output
    row = json.loads(plain(result.stdout))
    assert row["seats"][0]["cloned_from"]["at_turn"] == 1 and row["seats"][1]["cloned_from"]["at_turn"] == 1
    # The fork keeps the first turn's messages: the request asked and its answer.
    assert world.recorded["forked"] == [{"address": f"{CODER_AGENT}:sess-coder", "title": "", "at": 2}]
    lacks = invoke("clone", ROOT, "--seat", "coder", "--at", "7")
    assert lacks.exit_code != 0 and "Seat coder's session has 2 turns; there is no turn 7 to clone it at." in plain(lacks.output)
    half = invoke("clone", ROOT, "--seat", "coder")
    assert half.exit_code != 0 and "`--seat` and `--at` go together" in plain(half.output)


def test_clone_cuts_an_ended_seats_conversation_before_importing_it(world: World) -> None:
    result = invoke("clone", ROOT, "--seat", "reviewer", "--at", "1", "-o", "json")
    assert result.exit_code == 0, result.output
    [imported] = world.recorded["imported"]
    assert len(imported["messages"]) == 2
    assert json.loads(plain(result.stdout))["seats"][1]["cloned_from"]["how"] == "imported"


def test_clone_refuses_a_seat_whose_runtime_is_not_running(world: World) -> None:
    world.running.clear()
    result = invoke("clone", ROOT)
    assert result.exit_code != 0
    said = " ".join(plain(result.output).split())
    assert f"Seat coder's session {CODER_AGENT}:sess-coder is on runtime {RUNTIME}, which is not running: resume the runtime, then clone again." in said
    assert world.recorded["forked"] == [] and world.recorded["imported"] == []


def test_clone_refuses_an_ended_seat_whose_agent_no_runtime_runs(world: World) -> None:
    world.ended["sess-reviewer"]["runtime_uid"] = "rt-gone"
    result = invoke("clone", ROOT)
    assert result.exit_code != 0
    said = " ".join(plain(result.output).split())
    assert "Seat reviewer's session" in said and "runtime rt-gone that held its agent is not running" in said


# --- export and import (MH-24, MH-39) ----------------------------------------------------


def test_export_writes_the_team_then_each_seats_conversation(world: World, tmp_path: Path) -> None:
    out = tmp_path / "run.team-session.json"
    result = invoke("export", ROOT, "--out", str(out))
    assert result.exit_code == 0, result.output
    assert "Exported 2 seats, 3 turns, 6 messages" in plain(result.output)
    document = json.loads(out.read_text())
    assert document["format"] == "agent-teams-session/1"
    assert document["execution_id"] == ROOT and document["team"] == {"id": TEAM, "version": "0.0.1"} and document["state"] == "ended"
    coder, reviewer = document["seats"]
    assert (coder["id"], coder["agent"], coder["address"]) == ("coder", "shield-mvp-claude-code", f"{CODER_AGENT}:sess-coder")
    # The live one read from its runtime, the ended one from ai-agents: each the runtime's export.
    assert coder["conversation"] == world.conversations[f"{CODER_AGENT}:sess-coder"]
    assert reviewer["conversation"] == world.conversations[f"{REVIEWER_AGENT}:sess-reviewer"]


def test_export_refuses_a_run_whose_seat_kept_no_session(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    nobody = World(reviewer_session=None)
    monkeypatch.setattr(sessions_commands, "client", lambda: nobody)
    result = invoke("export", ROOT)
    assert result.exit_code != 0
    assert f"Team session {ROOT} cannot be exported: its seat reviewer kept no session." in plain(result.output)


def test_import_makes_a_new_paused_team_session_whose_seats_are_new_sessions(world: World, tmp_path: Path) -> None:
    out = tmp_path / "run.team-session.json"
    assert invoke("export", ROOT, "--out", str(out)).exit_code == 0
    result = invoke("import", str(out), "--runtime", RUNTIME, "-o", "json")
    assert result.exit_code == 0, result.output
    row = json.loads(plain(result.stdout))
    assert row["state"] == "paused" and row["team"]["id"] == TEAM
    assert row["lineage"]["forked_from"] is None and row["lineage"]["imported_from"]["digest"].startswith("sha256:")
    assert [one["id"] for one in row["seats"]] == ["coder", "reviewer"]
    assert [one["imported_from"] for one in row["seats"]] == [f"{CODER_AGENT}:sess-coder", f"{REVIEWER_AGENT}:sess-reviewer"]
    # Each seat's conversation imported onto the runtime's agent of its agentspec, under a new uid.
    imported = {one["address"]: one for one in world.recorded["imported"]}
    assert set(imported) == {one["address"] for one in row["seats"]}
    assert row["seats"][0]["address"].startswith(f"{CODER_AGENT}:") and row["seats"][1]["address"].startswith(f"{REVIEWER_AGENT}:")
    assert all(one["session_uid"] not in ("sess-coder", "sess-reviewer") for one in row["seats"])
    assert len(imported[row["seats"][0]["address"]]["messages"]) == 4
    assert TeamSessionStore().get(row["execution_id"])["state"] == "paused"
    # Resumed: a new root carrying the seats' sessions, through the control plane's
    # `executions.from-session` (decision U); the file then names the run.
    no_goal = invoke("resume", row["execution_id"])
    assert no_goal.exit_code != 0 and "has no goal to run on: say one with `--goal`" in plain(no_goal.output)
    resumed = invoke("resume", row["execution_id"], "--goal", "Go on with the review")
    assert resumed.exit_code == 0, resumed.output
    assert f"Opened run exec_new_run from team session {row['execution_id']}: each seat goes on from its session (coder: " in plain(resumed.output)
    [asked] = world.recorded["from_session"]
    assert asked["team"] == TEAM and asked["objective"] == {"goal": "Go on with the review"}
    assert asked["sessions"] == {one["id"]: one["session_uid"] for one in row["seats"]}
    kept = TeamSessionStore().get(row["execution_id"])
    assert kept["state"] == "open" and kept["run_execution_id"] == "exec_new_run"
    again = invoke("resume", row["execution_id"], "--goal", "Again")
    assert again.exit_code != 0 and "already runs as exec_new_run" in plain(again.output)


def test_import_refuses_an_unknown_team_a_single_session_a_stopped_runtime_and_an_agent_it_lacks(world: World, tmp_path: Path) -> None:
    out = tmp_path / "run.team-session.json"
    assert invoke("export", ROOT, "--out", str(out)).exit_code == 0
    document = json.loads(out.read_text())
    (tmp_path / "unknown.json").write_text(json.dumps({**document, "team": {"id": "no-such-team", "version": "1"}}))
    unknown = invoke("import", str(tmp_path / "unknown.json"), "--runtime", RUNTIME)
    assert unknown.exit_code != 0 and "No team 'no-such-team' is catalogued" in plain(unknown.output)
    (tmp_path / "one.json").write_text(json.dumps(document["seats"][0]["conversation"]))
    one = invoke("import", str(tmp_path / "one.json"), "--runtime", RUNTIME)
    assert one.exit_code != 0 and "import it with `agent sessions import`" in " ".join(plain(one.output).split())
    missing = invoke("import", str(tmp_path / "none.json"), "--runtime", RUNTIME)
    assert missing.exit_code != 0 and "There is no file" in plain(missing.output)
    stopped = invoke("import", str(out), "--runtime", "rt-gone")
    assert stopped.exit_code != 0 and "Runtime rt-gone is not running" in plain(stopped.output)
    world.runtime_agents = world.runtime_agents[:1]
    lacking = invoke("import", str(out), "--runtime", RUNTIME)
    assert lacking.exit_code != 0
    assert f"Runtime {RUNTIME} serves no agent for the seat reviewer (shield-mvp-codex)" in " ".join(plain(lacking.output).split())
    assert world.recorded["imported"] == []


# --- the local stores (--local) --------------------------------------------------------------


def test_the_local_verbs_read_a_self_hosted_servers_files(world: World) -> None:
    store, teams = FileSessionStore(), TeamSessionStore()
    store.append("local-coder", _entries("local-coder", 2), app_uid=f"team:{TEAM}", opened_by="me")
    teams.put({"execution_id": "run-local-1", "team": {"id": TEAM, "version": "0.0.1"}, "owner": {"uid": "me"}, "state": "open", "title": "", "seats": [{"id": "coder", "session_uid": "local-coder", "agent": "a", "harness": "claude-code"}], "lineage": {"forked_from": None, "imported_from": None}, "started_at": NOW})
    listed = json.loads(plain(invoke("list", "--local", "-o", "json").stdout))["sessions"]
    assert [one["execution_id"] for one in listed] == ["run-local-1"] and listed[0]["seats"][0]["turns"] == 2
    cloned = json.loads(plain(invoke("clone", "run-local-1", "--local", "-o", "json").stdout))
    assert cloned["state"] == "paused" and cloned["seats"][0]["cloned_from"] == {"uid": "local-coder", "at_turn": 2}
    assert store.describe(cloned["seats"][0]["session_uid"])["lineage"]["forked_from"] == {"uid": "local-coder", "at_turn": 2}
    ended = invoke("end", "run-local-1", "--local")
    assert ended.exit_code == 0 and teams.get("run-local-1")["state"] == "ended" and store.describe("local-coder")["state"] == "ended"
    resume = invoke("resume", "run-local-1", "--local")
    assert resume.exit_code != 0 and "clone it to go on" in plain(resume.output)
