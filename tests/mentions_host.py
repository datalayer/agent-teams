# Copyright (c) 2025-2026 Datalayer, Inc.
#
# BSD 3-Clause License

"""A stand-in for the runtime that holds the sessions (`agent_teams.mentions.host.Host`).

What a runtime answers from its own plumbing is answered here from plain
fields, and what it is told is kept: the tests of this package read both.
"""

from __future__ import annotations

import contextlib
import itertools
import json
import re
from types import SimpleNamespace
from typing import Any

#: What the stand-in withholds: anything that looks like a key.
_KEY = re.compile(r"sk-[A-Za-z0-9_-]{20,}")


class StandInTurns:
    """Each key runs once."""

    def __init__(self) -> None:
        self.kept: dict[Any, Any] = {}

    def key_of(self, caller: Any, source: str, event_id: str) -> Any:
        return (getattr(caller, "uid", ""), source, event_id)

    async def recall(self, key: Any) -> None:
        return None

    def claim(self, key: Any, **said: Any) -> tuple[Any, bool]:
        if key in self.kept:
            return self.kept[key], True
        turn = SimpleNamespace(state="running", **said)
        self.kept[key] = turn
        return turn, False

    async def keep(self, key: Any, turn: Any) -> None:
        self.kept[key] = turn

    async def release(self, key: Any) -> None:
        self.kept.pop(key, None)


class StandInHost:
    """A runtime of plain fields."""

    said_key = "said"
    turn_event = "agent.turn"
    listen_refused = ConnectionError

    def __init__(self) -> None:
        self.turns = StandInTurns()
        self.bearer = "token-of-ada"
        self.here: list[dict[str, Any]] = []
        self.attached: list[dict[str, Any]] = []
        self.reached: set[str] = set()
        self.offline: set[str] = set()
        self.context: list[dict[str, Any]] = []
        self.working: list[Any] = []
        self.delivered: list[dict[str, Any]] = []
        self.ran_here: list[str] = []
        self.takes_attached = True
        self.keys_url = "https://ai-agents.test/api/ai-agents/v1/keys"
        self.agents: set[str] = set()
        self.mentioned: list[dict[str, Any]] = []
        self.refuses: Any = None
        self._ids = itertools.count(1)

    def redact(self, text: str) -> str:
        return _KEY.sub("[withheld]", text)

    def new_id(self) -> str:
        return f"id-{next(self._ids)}"

    def runs_mentions(self, caller: Any) -> bool:
        return getattr(caller, "kind", "") in ("person", "local")

    def bearer_of(self, caller: Any) -> str:
        return self.bearer

    def context_of(self, live: Any) -> list[dict[str, Any]]:
        return list(self.context)

    @contextlib.contextmanager
    def posting_as(self, author: Any) -> Any:
        yield

    def tell_working(self, live: Any, working: Any, *, uid: str = "") -> None:
        self.working.append(working or {"ended": uid})

    def agents_here(self, live: Any, caller: Any, listed: set[str]) -> list[dict[str, Any]]:
        return [dict(row) for row in self.here if row["agent_uid"] not in listed]

    def is_served_here(self, agent_uid: str) -> bool:
        return any(row["agent_uid"] == agent_uid for row in self.here)

    async def one_here(self, live: Any, mentioned: Any, *said: Any) -> None:
        self.ran_here.append(mentioned["agent_uid"])

    def attached_mentionables(self, live: Any) -> list[dict[str, Any]]:
        return [dict(row) for row in self.attached]

    def attached_present(self, live: Any) -> set[str]:
        return set(self.reached)

    def offline_mentions(self, live: Any) -> set[str]:
        return set(self.offline)

    def deliver_attached(self, live: Any, mention: Any) -> bool:
        if self.takes_attached:
            self.delivered.append(dict(mention))
        return self.takes_attached


    def session_keys_url(self) -> str:
        return self.keys_url

    def runs_agent(self, agent_uid: str) -> bool:
        return agent_uid.upper() in self.agents

    def card_app(self, agent_uid: str) -> Any:
        return SimpleNamespace(name="Researcher", description="", version="1.0.0", tags=[])

    async def mention_turn(
        self, agent_uid: str, request: Any, mention: Any, said: Any, text: str, context_id: str, event_id: str
    ) -> Any:
        """One turn per event id, answered as an AG-UI stream; `refuses` is raised instead."""
        if self.refuses is not None:
            raise self.refuses
        key = self.turns.key_of(mention.poster, "mention", event_id)
        _, known = self.turns.claim(key)
        if not known:
            self.mentioned.append(
                {
                    "agent_uid": agent_uid,
                    "poster": mention.poster,
                    "said": said,
                    "text": text,
                    "context_id": context_id,
                    "event_id": event_id,
                    "authorization": request.headers.get("authorization"),
                }
            )
        events: list[dict[str, Any]] = [
            {"type": "CUSTOM", "name": "agent.session", "value": {"address": f"{agent_uid}:01JSSSSSSSSSSSSSSSSSSSSSSS"}},
            {"type": "CUSTOM", "name": self.turn_event, "value": {"turn": "turn-1", "replayed": known}},
        ]
        if not known:
            events.append({"type": "TEXT_MESSAGE_CONTENT", "messageId": "m", "delta": "Found it."})

        async def body() -> Any:
            for event in events:
                yield "data: " + json.dumps(event) + "\n\n"

        return SimpleNamespace(body_iterator=body())


class StandInSession:
    """A held session: what the relay reads of it, and what it is told."""

    def __init__(self, agent_uid: str, uid: str) -> None:
        self.uid = uid
        self.agent_uid = agent_uid
        self.agent_id = "writer"
        self.agent_name = "Writer"
        self.name = "Draft"
        self.address = f"{agent_uid}:{uid}"
        self.state = "open"
        self.runs_on: dict[str, Any] = {}
        self.messages: list[Any] = []
        self.ops: list[Any] = []
        self.told: list[Any] = []
        self.posted: list[str] = []
        self._task = None
        self._chat_runs: dict[str, Any] = {}

    def show_op(self, op: Any) -> None:
        self.ops.append(op)

    def said_ids(self) -> set[str]:
        return set()

    def _said_by_person(self, text: str) -> None:
        self.posted.append(text)

    async def _sync(self) -> None:
        return None

    def tell_said(self, before: Any, author: Any) -> None:
        self.told.append(author)

    def refusals(self) -> list[str]:
        """The sentences told to the poster alone."""
        return [op.body["said"]["content"] for op in self.ops if "only_for" in op.body]
