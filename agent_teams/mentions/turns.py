# Copyright (c) 2025-2026 Datalayer, Inc.
#
# BSD 3-Clause License

"""A turn told to the runtime of the agent it is for, under a token that signs all of it.

ai-agents tells an agent's runtime one turn (``POST`` `contract.TURNS_PATH`
under the API prefix) and reads nothing back: the agent answers with the
team tool ``team_reply`` (`mentions.tools`). What is told is one JSON
object, `TeamTurn`:

| Field | Says |
| --- | --- |
| ``session`` | The session the message was sent in, ``<AGENT_ULID>:<SESSION_ULID>`` |
| ``mode`` | ``team`` or ``session`` |
| ``request_id`` | What ``team_reply`` answers |
| ``message_id`` | The message of the session |
| ``text`` | The message, as the agent reads it |
| ``context`` | Session mode alone: what the agent has not read of the session |
| ``context_id`` | Team mode alone: the agent's own session to continue; ``""`` opens one |
| ``deadline`` | When its answer is late, in epoch seconds; 0 for none said |

Its one credential is a **mention token** (`tokens.MentionToken`) ai-agents
signs for that turn: this agent, this session, this message, sixty
seconds. The token says the hash of **the whole turn** (`tokens.turn_sha256`,
form `tokens.TURN_FORM`): every field above and the agent it is for. A
turn of which one field was changed on the way, added or taken out is not
the turn that was signed, and is refused. The poster's own sign-in never
travels.

**The sender** builds the call with `turn_call`: the headers and the body
to post, as they are. What is hashed is what is sent: the body is posted
with nothing trimmed or rewritten after it.

**The receiver** reads the body as a `TeamTurn` (a field it does not know
is refused), verifies the token with ai-agents' published keys
(`verifier.verify_async`, `MentionToken`), and runs the turn only when
`signs` says the token was signed for it::

    mention = await verify_async(token, MentionToken, keys=keys, audience=...)
    turn = TeamTurn.model_validate(body)
    if not signs(mention, turn):
        ...  # 401: nothing runs

A token of the earlier form, which said the hash of a text alone, is
refused when its claims are read (`tokens.MentionToken.from_claims`):
there is no reading of a turn whose fields no token signed.

**Speed.** Building a call is one hash and one signature, verifying one
is one signature check and one hash: no call of a service either way.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable, Dict, Tuple

from pydantic import BaseModel, ConfigDict, Field

from .contract import (
    SESSION_MODE,
    TEAM_MODE,
    TURN_CONTEXT_CHARS,
    TURN_TEXT_CHARS,
    Mode,
    turn_whole,
)
from .tokens import MentionToken, Poster, turn_sha256

__all__ = [
    "CONTEXT_IN_TEAM_MODE",
    "CONTEXT_ID_IN_SESSION_MODE",
    "Signer",
    "TeamTurn",
    "TurnCall",
    "signs",
    "turn_call",
]

#: Said of a turn told with a context in team mode.
CONTEXT_IN_TEAM_MODE = (
    "A turn carries a context in session mode alone: in team mode an agent's "
    "context is its own session."
)
#: Said of a turn told with a session to continue in session mode.
CONTEXT_ID_IN_SESSION_MODE = (
    "A turn continues a session of its agent in team mode alone: in session mode "
    "it is rebuilt from what it carries."
)

#: What ai-agents signs a session token with: its own ``sign_session_token``,
#: called ``sign(typ=, audience=, life_seconds=, claims=, jti=)`` and
#: answering ``(token, when it ends)``.
Signer = Callable[..., Tuple[str, int]]


class TeamTurn(BaseModel):
    """
    One turn, as the platform tells it to the runtime of the agent it is for.

    Attributes
    ----------
    session : str
        The session the message was sent in, ``<AGENT_ULID>:<SESSION_ULID>``.
    mode : Mode
        ``team`` or ``session``.
    request_id : str
        What ``team_reply`` answers.
    message_id : str
        The message of the session.
    text : str
        The message, as the agent reads it.
    context : str
        Session mode alone: what the agent has not read of the session.
    context_id : str
        Team mode alone: the agent's own session to continue, ``""`` to open one.
    deadline : float
        When its answer is late, in epoch seconds; 0 for none said.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    session: str = Field(min_length=1, max_length=64)
    mode: Mode
    request_id: str = Field(min_length=1, max_length=200)
    message_id: str = Field(min_length=1, max_length=64)
    text: str = Field(min_length=1, max_length=TURN_TEXT_CHARS)
    context: str = Field(default="", max_length=TURN_CONTEXT_CHARS)
    context_id: str = Field(default="", max_length=64)
    deadline: float = Field(default=0.0, ge=0.0, allow_inf_nan=False)


@dataclass(frozen=True)
class TurnCall:
    """A turn, ready to post to its agent's runtime at `contract.TURNS_PATH`."""

    #: The request's headers: the mention token, and what is sent.
    headers: Dict[str, str]
    #: The turn (`TeamTurn`, as JSON): posted as it is.
    body: Dict[str, Any]
    #: When the token ends, epoch seconds: the call is accepted before it.
    expires_at: int


def signs(mention: MentionToken, turn: TeamTurn) -> bool:
    """
    Say whether a verified mention token was signed for a turn, every field of it.

    Parameters
    ----------
    mention : MentionToken
        The token, verified.
    turn : TeamTurn
        The turn, as it was told.

    Returns
    -------
    bool
        False for a turn of another session or message than the token's,
        and for one of which any field is not the one that was signed.
    """
    if turn.session != mention.session or turn.message_id != mention.message_id:
        return False
    return mention.signs(
        request_id=turn.request_id,
        mode=turn.mode,
        text=turn.text,
        context=turn.context,
        context_id=turn.context_id,
        deadline=turn.deadline,
    )


def turn_call(
    sign: Signer,
    *,
    agent_uid: str,
    session: str,
    mode: Mode,
    request_id: str,
    message_id: str,
    text: str,
    poster: Poster,
    runs_as: str,
    verified: bool,
    context: str = "",
    context_id: str = "",
    deadline: float = 0.0,
) -> TurnCall:
    """
    Build the call that tells an agent's runtime one turn.

    The one credential in it is a mention token `sign` signs for this
    turn: this agent, this session, this message, sixty seconds, and the
    hash of the whole turn as it is sent. No sign-in of the poster is asked
    for, and none is sent.

    Parameters
    ----------
    sign : Signer
        ai-agents' ``sign_session_token``.
    agent_uid : str
        The agent the turn is for: the token's audience is its deployment.
    session : str
        The session the message was sent in, ``<AGENT_ULID>:<SESSION_ULID>``.
    mode : Mode
        The session's mode.
    request_id : str
        What ``team_reply`` answers (`store.Request.id`).
    message_id : str
        The message of the session.
    text : str
        The message as the agent is to read it (quoted).
    poster : Poster
        Who the turn runs for, as ai-agents read them from its own records.
    runs_as : str
        The handle of the account the session's agent is run as.
    verified : bool
        Whether ai-agents checked that the poster writes in the session.
    context : str
        Session mode: what the agent has not read of the session; ``""``
        for none.
    context_id : str
        Team mode: the agent's own session to continue; ``""`` opens one.
    deadline : float
        When the answer is late, in epoch seconds; 0 for none said.

    Returns
    -------
    TurnCall
        The headers and the body to post.

    Raises
    ------
    TokenRefused
        When what is given is not a turn of a session (an id that is no
        ULID, a message id, a name with a line break, a deadline that is
        no time).
    ValueError
        One sentence: a text that is empty or too long, a context too long
        (`contract.TURN_TEXT_REFUSED`, `contract.TURN_CONTEXT_REFUSED`), a
        context in team mode, a session to continue in session mode, or a
        turn that is otherwise no `TeamTurn`.
    """
    sent, before = text.strip(), context.strip()
    turn_whole(sent, before)
    continued = context_id.strip().upper()
    if before and mode != SESSION_MODE:
        raise ValueError(CONTEXT_IN_TEAM_MODE)
    if continued and mode != TEAM_MODE:
        raise ValueError(CONTEXT_ID_IN_SESSION_MODE)
    turn = TeamTurn(
        session=session.upper(),
        mode=mode,
        request_id=request_id,
        message_id=message_id,
        text=sent,
        context=before,
        context_id=continued,
        deadline=deadline,
    )
    mention = MentionToken(
        agent_uid=agent_uid.upper(),
        session=turn.session,
        message_id=turn.message_id,
        turn_sha256=turn_sha256(
            session=turn.session,
            agent_uid=agent_uid.upper(),
            message_id=turn.message_id,
            request_id=turn.request_id,
            mode=turn.mode,
            text=turn.text,
            context=turn.context,
            context_id=turn.context_id,
            deadline=turn.deadline,
        ),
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
    return TurnCall(
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
        body=turn.model_dump(mode="json"),
        expires_at=expires_at,
    )
