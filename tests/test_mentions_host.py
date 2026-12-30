# Copyright (c) 2025-2026 Datalayer, Inc.
#
# BSD 3-Clause License

"""The host of the mentions: found once, said outright, or refused in a sentence."""

from __future__ import annotations

import subprocess
import sys
from typing import Any

import pytest

from agent_teams.mentions import host as hosting
from agent_teams.mentions.contract import ONLY_FOR, only_for_of, reader_key, turn_key


class _Point:
    def __init__(self, value: str, found: Any) -> None:
        self.value = value
        self._found = found

    def load(self) -> Any:
        return lambda: self._found


@pytest.fixture(autouse=True)
def _no_host() -> Any:
    hosting.forget()
    yield
    hosting.forget()


def _declared(monkeypatch: pytest.MonkeyPatch, *points: _Point) -> list[str]:
    asked: list[str] = []

    def entry_points(*, group: str) -> list[_Point]:
        asked.append(group)
        return list(points)

    monkeypatch.setattr("importlib.metadata.entry_points", entry_points)
    return asked


def test_no_runtime_installed_is_said_in_a_sentence(monkeypatch: pytest.MonkeyPatch) -> None:
    _declared(monkeypatch)
    with pytest.raises(hosting.NotHosted, match="no runtime is installed"):
        hosting.host()


def test_two_runtimes_are_refused_by_name(monkeypatch: pytest.MonkeyPatch) -> None:
    _declared(monkeypatch, _Point("b:host", object()), _Point("a:host", object()))
    with pytest.raises(hosting.NotHosted, match=r"a:host, b:host"):
        hosting.host()


def test_the_declared_host_is_found_once(monkeypatch: pytest.MonkeyPatch) -> None:
    found = object()
    asked = _declared(monkeypatch, _Point("runtime:host", found))
    assert hosting.host() is found
    assert hosting.host() is found
    assert asked == [hosting.HOST_GROUP]


def test_a_host_said_outright_is_never_looked_for(monkeypatch: pytest.MonkeyPatch) -> None:
    asked = _declared(monkeypatch)
    said = object()
    hosting.serve(said)  # type: ignore[arg-type]
    assert hosting.host() is said
    assert asked == []
    hosting.serve(None)
    with pytest.raises(hosting.NotHosted):
        hosting.host()


def test_a_frame_names_its_one_reader() -> None:
    class Caller:
        kind = "person"
        uid = "u1"

    assert reader_key(Caller()) == "person:u1"
    assert only_for_of('{"op": {"body": {"%s": "person:u1"}}}' % ONLY_FOR) == "person:u1"
    assert only_for_of('{"op": {"body": {}}}') == ""
    assert only_for_of("not json") == "?"


def test_a_turn_is_keyed_by_session_message_and_agent() -> None:
    assert turn_key("A:S", "m1", "B") == "nexus:A:S:m1:B"


def test_the_package_imports_no_runtime_and_no_part_by_itself() -> None:
    """`import agent_teams.mentions` loads no part, and no part loads a runtime."""
    code = (
        "import sys, agent_teams.mentions\n"
        "assert not [m for m in sys.modules if m.startswith('agent_teams.mentions.')], 'a part'\n"
        "import agent_teams.mentions.relay, agent_teams.mentions.mentionable\n"
        "import agent_teams.mentions.a2a, agent_teams.mentions.drive\n"
        "import agent_teams.mentions.attach_tools, agent_teams.mentions.invites\n"
        "loaded = [m for m in sys.modules if m.split('.')[0] in "
        "('agent_runtimes', 'pydantic_ai', 'httpx', 'datalayer_core', 'reactor')]\n"
        "assert not loaded, loaded\n"
    )
    ran = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)  # noqa: S603
    assert ran.returncode == 0, ran.stderr
