# Copyright (c) 2025-2026 Datalayer, Inc.
#
# BSD 3-Clause License

"""A mention sent to an agent over A2A, with the mentions extension.

ai-agents relays a person's mention of an agent in a session S to the
agent's runtime (`contract.A2A_PATH`), with a **mention token** it signs
for that one mention (`tokens.MentionToken`). The poster's own sign-in
never travels: it is not sent, and it is not accepted.

- ``GET  {api}/agents/{agent_uid}/a2a/.well-known/agent-card.json``: the
  agent's card, whose ``capabilities.extensions`` declares `EXTENSION_URI`
  (`contract.mention_extension`), required;
- ``POST {api}/agents/{agent_uid}/a2a/``: JSON-RPC ``message/send`` or
  ``message/stream``, the extension activated (the ``A2A-Extensions``
  header, or the message's ``extensions``), the mention in the message's
  ``metadata[EXTENSION_URI]`` (`contract.MentionMetadata`), its text the
  message's text parts, and ``Authorization: Bearer <mention token>``.

**The sender** (ai-agents) builds the call with `mention_call`: it gives a
signer (its own ``sign_session_token``), who posted, where and what, and
gets the headers and the body to post. Nothing else is in the headers.

**The receiver** (`answer`) takes the mention token and no other
credential. It verifies it here, with ai-agents' published keys
(`verifier.PublishedKeys`, at the URL the host says: no call per mention),
and refuses in one sentence when: there is no token, or one that does not
verify (a person's sign-in, an expired token, another signer: 401); it is
for another agent than the route's, or this runtime is not that agent's
deployment (403, 404); the message's metadata or its text are not the ones
the token was signed for (401); it was presented already (409); the runtime
does not know where the keys are published (503).

**What runs.** The turn is the poster's, as the token names them, in a session
of its own the host opens from the token's claims
(`host.Host.mention_turn`) with ``runs_on: {kind: session, address: S}``:
the agent's level lets the poster in or refuses, the account the agent is
run as pays, and nothing is relayed from that session: an agent asks another by
the team tool `team_ask` alone (`mentions.tools`). That session holds no sign-in of the poster: a tool
that acts in the poster's name is refused there. The message's
``contextId``, the session it last answered that poster in from S, is
continued; one the runtime no longer holds is replaced by a new one. Each
(S, message, agent) runs once: the token's ``jti`` is the turn's id, a
token presented twice is refused, and a mention signed again for a turn
that ran is answered the original turn, ``metadata[EXTENSION_URI].replayed``.

**What it answers.** A task: ``contextId`` the agent's session,
``status.state`` ``completed`` with the answer as its one text artifact, or
``failed`` with the reason as its status message. ``message/stream`` says
the task ``working`` as soon as the session is open, then the artifact and
the final status. A refusal before anything runs is a JSON-RPC error in one
sentence, with the HTTP status it is refused with.
"""

from __future__ import annotations

import json
import re
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, AsyncIterator, Callable, Dict, List, Mapping, Optional, Tuple

from fastapi import HTTPException, Request
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import ValidationError

from .contract import (
    EXTENSION_URI,
    EXTENSIONS_HEADER,
    TURN_TEXT_CHARS,
    MentionMetadata,
    mention_extension,
    turn_key,
    turn_whole,
)
from .host import NoSessionKeys, host
from .presented import _KEYS  # noqa: F401 - the one set of keys, as a test holds it
from .presented import forget as forget_presented
from .presented import published_keys
from .proofs import ReplaySet
from .tokens import MentionToken, Poster, TokenRefused, agent_audience, text_sha256
from .verifier import PublishedKeys, verify_async

__all__ = ["MentionCall", "Signer", "answer", "card", "event_id_of", "forget", "mention_call"]

#: The methods a mention is sent with.
SEND = "message/send"
STREAM = "message/stream"

#: JSON-RPC's codes, and the one a refusal of the session API is said with.
PARSE_ERROR = -32700
INVALID_REQUEST = -32600
METHOD_NOT_FOUND = -32601
INVALID_PARAMS = -32602
REFUSED = -32000

#: The longest text a mention is sent with (`contract.TURN_TEXT_CHARS`): the
#: message as its agent reads it. The context of a shared session is sent
#: beside it, in a field of its own with its own bound
#: (`contract.TURN_CONTEXT_CHARS`), and the agent takes the two
#: (`contract.turn_whole`, `contract.TURN_CHARS`).
MAX_TEXT = TURN_TEXT_CHARS

_ULID = re.compile(r"[0-9A-Za-z]{26}")


#: What ai-agents signs a session token with: its own ``sign_session_token``,
#: called ``sign(typ=, audience=, life_seconds=, claims=, jti=)`` and
#: answering ``(token, when it ends)``.
Signer = Callable[..., Tuple[str, int]]


@dataclass(frozen=True)
class MentionCall:
    """A mention, ready to post to the mentioned agent's runtime at `contract.A2A_PATH`."""

    #: The request's headers: the mention token, the extension, what is accepted.
    headers: Dict[str, str]
    #: The JSON-RPC request.
    body: Dict[str, Any]
    #: When the token ends, epoch seconds: the call is accepted before it.
    expires_at: int


def _sent(text: str) -> str:
    """A mention's text as it is sent, read and hashed: without the blanks around it."""
    return text.strip()


def mention_call(
    sign: Signer,
    *,
    agent_uid: str,
    session: str,
    message_id: str,
    text: str,
    poster: Poster,
    agent_runs_as: Mapping[str, str],
    runs_as: str,
    verified: bool,
    context_id: str = "",
    stream: bool = True,
    context: str = "",
) -> MentionCall:
    """
    Build the A2A call that hands a mention to the agent it names.

    The one credential in it is a mention token `sign` signs for this
    mention: this agent, this session, this message, this text, sixty
    seconds. No sign-in of the poster is asked for, and none is sent.

    The text and the context are two fields, each with its own bound
    (`contract.TURN_TEXT_CHARS`, `contract.TURN_CONTEXT_CHARS`): the text
    is the message's text part, the context goes in the mention's metadata.
    The token is signed for the whole the agent takes of them
    (`contract.turn_whole`), so neither is changed on the way.

    Parameters
    ----------
    sign : Signer
        ai-agents' ``sign_session_token``.
    agent_uid : str
        The agent mentioned: the token's audience is its deployment.
    session : str
        The session S it is mentioned in, ``<AGENT_ULID>:<SESSION_ULID>``.
    message_id : str
        The message of S that names it.
    text : str
        The mention as the agent is to read it (quoted): what the token's
        hash is of.
    poster : Poster
        Who posted it, as ai-agents read them from its own records.
    agent_runs_as : Mapping
        The account the mentioned agent is run as, ``{kind, handle}``, as
        the poster was shown it.
    runs_as : str
        The handle of the account S's agent is run as.
    verified : bool
        Whether ai-agents checked that the poster writes in S.
    context_id : str
        The session the agent last answered this poster in from S, to
        continue; ``""`` opens one.
    stream : bool
        ``message/stream`` (the default) or ``message/send``.
    context : str
        What was said in a shared session before the message, for an agent
        run as the session's account; ``""`` for none (team mode, and an
        agent of another account).

    Returns
    -------
    MentionCall
        The headers and the body to post.

    Raises
    ------
    TokenRefused
        When what is given is not a mention (an id that is no ULID, a
        message id, a name with a line break).
    ValueError
        When the text is empty or too long, or the context too long: one
        sentence (`contract.TURN_TEXT_REFUSED`, `contract.TURN_CONTEXT_REFUSED`).
    """
    sent = _sent(text)
    before = _sent(context)
    whole = turn_whole(sent, before)
    mention = MentionToken(
        agent_uid=agent_uid.upper(),
        session=session.upper(),
        message_id=message_id,
        text_sha256=text_sha256(whole),
        poster=poster,
        runs_as=runs_as,
        verified=verified,
    )
    token, expires_at = sign(
        typ=MentionToken.TYP,
        audience=mention.audience,
        life_seconds=MentionToken.LIFE_S,
        claims=mention.claims(),
        jti=mention.jti,
    )
    message: Dict[str, Any] = {
        "role": "user",
        "messageId": mention.jti,
        "parts": [{"text": sent, "mediaType": "text/plain"}],
        "extensions": [EXTENSION_URI],
        "metadata": {
            EXTENSION_URI: {
                "mentioned_in": mention.session,
                "poster": poster.uid,
                "message_id": message_id,
                "runs_as": dict(agent_runs_as),
                **({"context": before} if before else {}),
            }
        },
    }
    if context_id:
        message["contextId"] = context_id
    return MentionCall(
        headers={
            "Authorization": f"Bearer {token}",
            EXTENSIONS_HEADER: EXTENSION_URI,
            "Accept": "text/event-stream" if stream else "application/json",
        },
        body={
            "jsonrpc": "2.0",
            "id": message_id,
            "method": STREAM if stream else SEND,
            "params": {
                "message": message,
                "configuration": {"acceptedOutputModes": ["text/plain"]},
            },
        },
        expires_at=expires_at,
    )


#: The mention tokens presented lately: one set per process.
_SEEN: List[ReplaySet] = []


def forget() -> None:
    """Forget the keys held and the tokens seen (a test)."""
    forget_presented()
    _SEEN.clear()


def _keys() -> PublishedKeys:
    # One set of published keys per process, whatever presents a token.
    return published_keys()


def _seen() -> ReplaySet:
    if not _SEEN:
        _SEEN.append(ReplaySet())
    return _SEEN[0]


class _Refused(Exception):
    """A mention refused before anything runs: its sentence and its HTTP status."""

    def __init__(self, status: int, sentence: str) -> None:
        super().__init__(sentence)
        self.status = status
        self.sentence = sentence


async def _presented(agent_uid: str, request: Request) -> MentionToken:
    """The mention token the request presents, verified: for the route's
    agent, on the runtime that is its deployment."""
    scheme, _, token = (request.headers.get("authorization") or "").partition(" ")
    token = token.strip()
    if scheme.lower() != "bearer" or not token:
        raise _Refused(
            401, "A mention is sent with a mention token signed by ai-agents: none was presented."
        )
    try:
        keys = _keys()
    except NoSessionKeys as unset:
        raise _Refused(503, str(unset)) from None
    try:
        mention = await verify_async(
            token, MentionToken, keys=keys, audience=agent_audience(agent_uid.upper())
        )
    except TokenRefused as refused:
        if refused.reason == "audience":
            raise _Refused(403, "The mention token is for another agent.") from None
        raise _Refused(401, f"The mention token is refused: {refused}") from None
    if not host().runs_agent(agent_uid):
        raise _Refused(404, f"No agent {agent_uid.upper()} is on this runtime.")
    return mention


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
                        "A mention token signed by ai-agents for this agent, this "
                        "message and this text (typ mention+jwt). A person's sign-in "
                        "is refused."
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
    try:
        mention = await _presented(agent_uid, request)
    except _Refused as refused:
        return _error(request_id, REFUSED, refused.sentence, refused.status)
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
    try:
        # The two bounds, where the sender checked them: the agent takes this whole.
        text = turn_whole(_text_of(message), said.context)
    except ValueError as too_long:
        return _error(request_id, INVALID_PARAMS, str(too_long))
    context_id = str(message.get("contextId") or "").strip().upper()
    if context_id and not _ULID.fullmatch(context_id):
        return _error(
            request_id,
            INVALID_PARAMS,
            f"contextId {context_id!r} is no session of this agent.",
        )
    event_id = event_id_of(said, agent_uid)
    if (
        said.mentioned_in != mention.session
        or said.message_id != mention.message_id
        or said.poster != mention.poster.uid
        or event_id != mention.jti
    ):
        return _error(
            request_id,
            REFUSED,
            "The mention token was signed for another mention than the message says.",
            401,
        )
    if not mention.says(text):
        return _error(
            request_id, REFUSED, "The mention token was signed for another text.", 401
        )
    seen = _seen()
    try:
        replayed = seen.seen(mention.jti)
    except TokenRefused as busy:
        return _error(request_id, REFUSED, str(busy), 429)
    if replayed:
        return _error(
            request_id, REFUSED, "This mention token was presented already: a mention runs once.", 409
        )
    try:
        streamed = await host().mention_turn(
            agent_uid, request, mention, said, text, context_id, event_id
        )
    except HTTPException as refused:
        # Nothing ran: the mention may be sent again.
        seen.forget(mention.jti)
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
