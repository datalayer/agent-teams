# Copyright (c) 2025-2026 Datalayer, Inc.
#
# BSD 3-Clause License

"""A mention sent to an agent over A2A, with the mentions extension.

ai-agents relays a person's mention of an agent in a session S to the
agent's runtime as that person (`contract.A2A_PATH`):

- ``GET  {api}/agents/{agent_uid}/a2a/.well-known/agent-card.json``: the
  agent's card, whose ``capabilities.extensions`` declares `EXTENSION_URI`
  (`contract.mention_extension`), required;
- ``POST {api}/agents/{agent_uid}/a2a/``: JSON-RPC ``message/send`` or
  ``message/stream``, the extension activated (the ``A2A-Extensions``
  header, or the message's ``extensions``), the mention in the message's
  ``metadata[EXTENSION_URI]`` (`contract.MentionMetadata`), its text the
  message's text parts, the poster's own bearer token.

**What runs.** The turn runs as the poster, in a session of its own the
host opens by its session API's own path (`host.Host.mention_turn`) with
``runs_on: {kind: session, address: S}``: the agent's level lets the poster
in or refuses, the account the agent runs as pays, and nothing is relayed
from that session (`contract.MAX_HOPS`). The message's ``contextId``, the
session it last answered that poster in from S, is continued; one the
runtime no longer holds is replaced by a new one. Each (S, message, agent) runs once: a retry
is answered the original turn, ``metadata[EXTENSION_URI].replayed``.

**What it answers.** A task: ``contextId`` the agent's session,
``status.state`` ``completed`` with the answer as its one text artifact, or
``failed`` with the reason as its status message. ``message/stream`` says
the task ``working`` as soon as the session is open, then the artifact and
the final status. A refusal before anything runs is a JSON-RPC error in one
sentence, with the HTTP status the session API refuses with.
"""

from __future__ import annotations

import json
import re
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, AsyncIterator, Dict, List, Optional

from fastapi import HTTPException, Request
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import ValidationError

from .contract import (
    EXTENSION_URI,
    EXTENSIONS_HEADER,
    MentionMetadata,
    mention_extension,
    turn_key,
)
from .host import host

__all__ = ["answer", "card", "event_id_of"]

#: The methods a mention is sent with.
SEND = "message/send"
STREAM = "message/stream"

#: JSON-RPC's codes, and the one a refusal of the session API is said with.
PARSE_ERROR = -32700
INVALID_REQUEST = -32600
METHOD_NOT_FOUND = -32601
INVALID_PARAMS = -32602
REFUSED = -32000

#: The longest text a mention is sent with: the quoted mention and its context.
MAX_TEXT = 32000

_ULID = re.compile(r"[0-9A-Za-z]{26}")


def event_id_of(said: MentionMetadata, agent_uid: str) -> str:
    """The host's id of a mention's turn: one per (S, message, agent)."""
    return turn_key(said.mentioned_in, said.message_id, agent_uid.upper())


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _headers() -> Dict[str, str]:
    return {EXTENSIONS_HEADER: EXTENSION_URI}


def _error(
    request_id: Any, code: int, sentence: str, status: int = 200
) -> JSONResponse:
    return JSONResponse(
        {
            "jsonrpc": "2.0",
            "id": request_id,
            "error": {"code": code, "message": sentence},
        },
        status_code=status,
        headers=_headers(),
    )


def _activated(request: Request, message: Dict[str, Any]) -> bool:
    """Whether the request activates the extension: in its header, or its message's ``extensions``."""
    header = request.headers.get(EXTENSIONS_HEADER) or ""
    named = {uri.strip() for uri in header.split(",") if uri.strip()}
    listed = message.get("extensions")
    if isinstance(listed, list):
        named.update(str(uri) for uri in listed)
    return EXTENSION_URI in named


def _text_of(message: Dict[str, Any]) -> str:
    parts = message.get("parts")
    if not isinstance(parts, list):
        return ""
    return "\n".join(
        part["text"]
        for part in parts
        if isinstance(part, dict) and isinstance(part.get("text"), str)
    ).strip()


async def card(agent_uid: str, request: Request) -> Dict[str, Any]:
    """The agent's A2A card: where a mention is sent, and the extension it takes."""
    app = host().card_app(agent_uid)
    url = str(request.url).split("/.well-known/", 1)[0] + "/"
    return {
        "name": app.name,
        "description": app.description or app.name,
        "version": str(app.version or "1.0.0"),
        "supportedInterfaces": [
            {"protocolBinding": "JSONRPC", "url": url, "protocolVersion": "1.0"}
        ],
        "capabilities": {
            "streaming": True,
            "pushNotifications": False,
            "extensions": [mention_extension()],
        },
        "defaultInputModes": ["text/plain"],
        "defaultOutputModes": ["text/plain"],
        "skills": [
            {
                "id": agent_uid.upper(),
                "name": app.name,
                "description": app.description or app.name,
                "tags": list(app.tags),
                "inputModes": ["text/plain"],
                "outputModes": ["text/plain"],
            }
        ],
        "securitySchemes": {
            "datalayer": {
                "httpAuthSecurityScheme": {
                    "scheme": "Bearer",
                    "bearerFormat": "JWT",
                    "description": (
                        "The poster's own Datalayer token: the mention runs as them."
                    ),
                }
            }
        },
        "securityRequirements": [{"schemes": {"datalayer": []}}],
    }


@dataclass
class _Read:
    """What a turn's AG-UI events said."""

    address: str = ""
    task: str = ""
    replayed: bool = False
    failed: str = ""
    texts: Dict[str, List[str]] = field(default_factory=dict)

    def read(self, event: Dict[str, Any]) -> None:
        turn_event = host().turn_event
        kind = event.get("type")
        if kind == "CUSTOM":
            value = event.get("value") or {}
            if event.get("name") == "agent.session":
                self.address = str(value.get("address") or self.address)
            elif event.get("name") == turn_event:
                self.task = str(value.get("turn") or self.task)
                self.replayed = bool(value.get("replayed"))
        elif kind == "TEXT_MESSAGE_CONTENT":
            self.texts.setdefault(str(event.get("messageId") or ""), []).append(
                str(event.get("delta") or "")
            )
        elif kind == "RUN_ERROR":
            self.failed = str(event.get("message") or "its turn failed")

    @property
    def started(self) -> bool:
        return bool(self.address and self.task)

    @property
    def context(self) -> str:
        return self.address.partition(":")[2]

    @property
    def answer(self) -> str:
        return "\n\n".join(
            text
            for text in ("".join(parts).strip() for parts in self.texts.values())
            if text
        )

    def task_id(self) -> str:
        if not self.task:
            self.task = uuid.uuid4().hex
        return self.task

    def artifact(self) -> Optional[Dict[str, Any]]:
        answer = self.answer
        if not answer or self.replayed:
            return None
        return {
            "artifactId": f"{self.task_id()}-answer",
            "name": "answer",
            "parts": [{"text": answer, "mediaType": "text/plain"}],
        }

    def status(self) -> Dict[str, Any]:
        if self.replayed or (self.answer and not self.failed):
            return {"state": "completed", "timestamp": _now()}
        why = self.failed or "it answered nothing"
        return {
            "state": "failed",
            "timestamp": _now(),
            "message": {
                "role": "agent",
                "messageId": uuid.uuid4().hex,
                "parts": [{"text": why}],
            },
        }

    def metadata(self) -> Dict[str, Any]:
        return {EXTENSION_URI: {"session": self.address, "replayed": self.replayed}}


async def _events(streamed: Any) -> AsyncIterator[Dict[str, Any]]:
    """The AG-UI events of a turn's stream, each as it comes."""
    buffer = ""
    iterator = streamed.body_iterator
    try:
        async for chunk in iterator:
            buffer += chunk.decode() if isinstance(chunk, bytes) else str(chunk)
            while "\n\n" in buffer:
                block, buffer = buffer.split("\n\n", 1)
                data = "".join(
                    line[5:].strip()
                    for line in block.splitlines()
                    if line.startswith("data:")
                )
                if not data:
                    continue
                try:
                    event = json.loads(data)
                except ValueError:
                    continue
                if isinstance(event, dict):
                    yield event
    finally:
        closing = getattr(iterator, "aclose", None)
        if closing is not None:
            await closing()


def _task(read: _Read, *, final: bool) -> Dict[str, Any]:
    task: Dict[str, Any] = {
        "id": read.task_id(),
        "contextId": read.context,
        "status": read.status() if final else {"state": "working", "timestamp": _now()},
        "metadata": read.metadata(),
    }
    artifact = read.artifact() if final else None
    if artifact:
        task["artifacts"] = [artifact]
    return task


def _sse(request_id: Any, result: Dict[str, Any]) -> str:
    return (
        "data: "
        + json.dumps(
            {"jsonrpc": "2.0", "id": request_id, "result": result},
            separators=(",", ":"),
        )
        + "\n\n"
    )


async def _streamed(request_id: Any, streamed: Any) -> AsyncIterator[str]:
    """
    Stream ``message/stream``: the task ``working`` once its session is open.

    Then its answer and its final status.

    Yields
    ------
    str
        Each event, as a server-sent event's data.
    """
    read = _Read()
    told = False
    async for event in _events(streamed):
        read.read(event)
        if not told and read.started:
            told = True
            yield _sse(request_id, {"task": _task(read, final=False)})
    if not told:
        yield _sse(request_id, {"task": _task(read, final=False)})
    artifact = read.artifact()
    if artifact:
        yield _sse(
            request_id,
            {
                "artifactUpdate": {
                    "taskId": read.task_id(),
                    "contextId": read.context,
                    "artifact": artifact,
                    "lastChunk": True,
                }
            },
        )
    yield _sse(
        request_id,
        {
            "statusUpdate": {
                "taskId": read.task_id(),
                "contextId": read.context,
                "status": read.status(),
                "metadata": read.metadata(),
            }
        },
    )


async def answer(agent_uid: str, request: Request) -> Any:
    """Answer one A2A request sending a mention: see the module."""
    try:
        envelope = json.loads(await request.body())
    except ValueError:
        return _error(None, PARSE_ERROR, "The A2A request is not JSON.", 400)
    if (
        not isinstance(envelope, dict)
        or envelope.get("jsonrpc") != "2.0"
        or not isinstance(envelope.get("method"), str)
    ):
        return _error(
            envelope.get("id") if isinstance(envelope, dict) else None,
            INVALID_REQUEST,
            'The A2A request is a JSON-RPC 2.0 object: "jsonrpc": "2.0", an id and a method.',
            400,
        )
    request_id = envelope.get("id")
    method = envelope["method"]
    if method not in (SEND, STREAM):
        return _error(
            request_id,
            METHOD_NOT_FOUND,
            f"A mention is sent with {SEND} or {STREAM}, not {method}.",
        )
    params = envelope.get("params")
    message = params.get("message") if isinstance(params, dict) else None
    if not isinstance(message, dict):
        return _error(request_id, INVALID_PARAMS, "The A2A request carries no message.")
    if not _activated(request, message):
        return _error(
            request_id,
            INVALID_REQUEST,
            f"This route answers mentions only: activate {EXTENSION_URI} "
            f"in the {EXTENSIONS_HEADER} header.",
        )
    metadata = message.get("metadata")
    try:
        said = MentionMetadata.model_validate(
            metadata.get(EXTENSION_URI) if isinstance(metadata, dict) else None
        )
    except ValidationError as invalid:
        wrong = "; ".join(
            f"{'.'.join(str(part) for part in error.get('loc', ())) or 'it'}: "
            f"{error.get('msg')}"
            for error in invalid.errors(include_url=False, include_context=False)
        )
        return _error(
            request_id,
            INVALID_PARAMS,
            f"The mention in the message's metadata[{EXTENSION_URI}] does not hold: {wrong}.",
        )
    text = _text_of(message)
    if not text or len(text) > MAX_TEXT:
        return _error(
            request_id,
            INVALID_PARAMS,
            f"A mention is sent as text, of 1 to {MAX_TEXT} characters.",
        )
    context_id = str(message.get("contextId") or "").strip().upper()
    if context_id and not _ULID.fullmatch(context_id):
        return _error(
            request_id,
            INVALID_PARAMS,
            f"contextId {context_id!r} is no session of this agent.",
        )
    try:
        streamed = await host().mention_turn(
            agent_uid, request, said, text, context_id, event_id_of(said, agent_uid)
        )
    except HTTPException as refused:
        return _error(request_id, REFUSED, str(refused.detail), refused.status_code)
    if method == STREAM:
        return StreamingResponse(
            _streamed(request_id, streamed),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "X-Accel-Buffering": "no",
                **_headers(),
            },
        )
    read = _Read()
    async for event in _events(streamed):
        read.read(event)
    return JSONResponse(
        {
            "jsonrpc": "2.0",
            "id": request_id,
            "result": {"task": _task(read, final=True)},
        },
        headers=_headers(),
    )
