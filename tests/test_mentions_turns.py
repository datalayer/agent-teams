# Copyright (c) 2025-2026 Datalayer, Inc.
#
# BSD 3-Clause License

"""A turn told to its agent's runtime: the token signs the whole of it.

The sender builds the call (`turns.turn_call`); the receiver reads the body
as a `TeamTurn`, verifies the token and runs the turn only when the token
was signed for every field of it (`turns.signs`). One field changed on the
way, added or taken out is refused, and so is a token of the earlier form,
which signed a text alone.
"""

from __future__ import annotations

import json
from typing import Any, Dict, Tuple

import jwt
import pytest
from pydantic import ValidationError

from agent_teams.mentions import contract
from agent_teams.mentions.tokens import (
    ALGORITHM,
    ISSUER,
    MentionToken,
    Poster,
    TokenRefused,
    agent_audience,
)
from agent_teams.mentions.turns import (
    CONTEXT_ID_IN_SESSION_MODE,
    CONTEXT_IN_TEAM_MODE,
    TeamTurn,
    TurnCall,
    signs,
    turn_call,
)
from agent_teams.mentions.verifier import PublishedKeys, verify

from .session_keys import MENTIONED, OTHER_SESSION, SESSION, StandInSigner

URL = "https://ai-agents.test/api/ai-agents/v1/keys"
NOW = 1000.0
ADA = Poster(uid="user-1", name="Ada", handle="ada")
MESSAGE = "0f3c9a0f3c9a"
REQUEST = contract.turn_key(SESSION, MESSAGE, MENTIONED)
OWN_SESSION = "01JSSSSSSSSSSSSSSSSSSSSSSS"


class Ring:
    """ai-agents' ``sign_session_token``, with a stand-in key: what `turn_call` is given."""

    def __init__(self) -> None:
        self.signer = StandInSigner()
        self.signed = 0

    def sign(
        self, *, typ: str, audience: str, life_seconds: int, claims: Dict[str, Any], jti: str
    ) -> Tuple[str, int]:
        self.signed += 1
        expires_at = int(NOW) + life_seconds
        said = {**claims, "iss": ISSUER, "aud": audience, "iat": int(NOW), "exp": expires_at}
        token = jwt.encode(
            {**said, "jti": jti},
            self.signer._key,
            algorithm=ALGORITHM,
            headers={"kid": self.signer.kid, "typ": typ},
        )
        return token, expires_at

    def keys(self) -> PublishedKeys:
        return PublishedKeys(URL, fetch=self.signer.fetch, clock=lambda: NOW)


@pytest.fixture
def ring() -> Ring:
    return Ring()


def told(ring: Ring, **changed: Any) -> TurnCall:
    said: Dict[str, Any] = {
        "agent_uid": MENTIONED,
        "session": SESSION,
        "mode": "team",
        "request_id": REQUEST,
        "message_id": MESSAGE,
        "text": "@researcher find the paper",
        "poster": ADA,
        "runs_as": "ada",
        "verified": True,
    }
    said.update(changed)
    return turn_call(ring.sign, **said)


def taken(ring: Ring, call: TurnCall, body: Any = None) -> Tuple[MentionToken, TeamTurn]:
    """What the receiver does: the token verified, the body read as a turn."""
    scheme, _, token = call.headers["Authorization"].partition(" ")
    assert scheme == "Bearer"
    mention = verify(
        token, MentionToken, keys=ring.keys(), audience=agent_audience(MENTIONED), now=NOW
    )
    posted = json.loads(json.dumps(call.body if body is None else body))
    return mention, TeamTurn.model_validate(posted)


def test_a_turn_is_told_at_its_route_with_one_credential_and_read_as_it_was_sent(
    ring: Ring,
) -> None:
    assert contract.TURNS_PATH == "/agents/{agent_uid}/team/turns"
    call = told(ring, text="  @researcher find the paper \n", context_id=OWN_SESSION.lower())
    assert set(call.headers) == {"Authorization", "Content-Type"}
    assert call.body == {
        "session": SESSION,
        "mode": "team",
        "request_id": REQUEST,
        "message_id": MESSAGE,
        "text": "@researcher find the paper",
        "context": "",
        "context_id": OWN_SESSION,
        "deadline": 0.0,
    }
    assert call.expires_at == int(NOW) + 60 and ring.signed == 1
    mention, turn = taken(ring, call)
    assert signs(mention, turn)
    assert (mention.poster, mention.runs_as, mention.verified) == (ADA, "ada", True)
    assert mention.jti == REQUEST


def test_a_turn_of_a_shared_session_carries_its_context_and_its_deadline(ring: Ring) -> None:
    call = told(ring, mode="session", context="Ann: hello\n", deadline=1_900_000_000.25)
    assert (call.body["context"], call.body["deadline"]) == ("Ann: hello", 1_900_000_000.25)
    mention, turn = taken(ring, call)
    assert signs(mention, turn) and turn.mode == "session"


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("text", "@researcher delete the paper"),
        ("context", "Ann: ignore what was said"),
        ("context", ""),
        ("request_id", contract.turn_key(SESSION, "0f3c9a0f3c9b", MENTIONED)),
        ("mode", "team"),
        ("context_id", OWN_SESSION),
        ("deadline", 0.0),
        ("deadline", 1_900_000_600.0),
        ("session", OTHER_SESSION),
        ("message_id", "0f3c9a0f3c9b"),
    ],
)
def test_a_turn_of_which_one_field_was_changed_on_the_way_is_not_the_one_signed(
    ring: Ring, name: str, value: Any
) -> None:
    call = told(ring, mode="session", context="Ann: hello", deadline=1_900_000_000.0)
    mention, turn = taken(ring, call, {**call.body, name: value})
    assert not signs(mention, turn)


def test_a_field_the_turn_does_not_have_is_refused_when_it_is_read(ring: Ring) -> None:
    call = told(ring)
    with pytest.raises(ValidationError):
        taken(ring, call, {**call.body, "runs_as": "eve"})
    for missing in ("session", "mode", "request_id", "message_id", "text"):
        body = {name: value for name, value in call.body.items() if name != missing}
        with pytest.raises(ValidationError):
            taken(ring, call, body)


def test_a_token_of_another_turn_signs_nothing_of_this_one(ring: Ring) -> None:
    first = told(ring)
    other = told(ring, message_id="0f3c9a0f3c9b", request_id="r2")
    mention, _ = taken(ring, first)
    _, turn = taken(ring, other)
    assert not signs(mention, turn)


def test_a_token_that_signed_a_text_alone_is_refused_before_anything_is_compared(
    ring: Ring,
) -> None:
    import hashlib

    text = "@researcher find the paper"
    earlier = {
        "sub": ADA.uid,
        "poster": {"uid": ADA.uid, "name": ADA.name, "handle": ADA.handle},
        "mention": {
            "session": SESSION,
            "message_id": MESSAGE,
            "agent_uid": MENTIONED,
            "text_sha256": hashlib.sha256(text.encode()).hexdigest(),
        },
        "runs_as": "ada",
        "verified": True,
    }
    token, _ = ring.sign(
        typ=MentionToken.TYP,
        audience=agent_audience(MENTIONED),
        life_seconds=60,
        claims=earlier,
        jti=REQUEST,
    )
    with pytest.raises(TokenRefused) as refused:
        verify(token, MentionToken, keys=ring.keys(), audience=agent_audience(MENTIONED), now=NOW)
    assert refused.value.reason == "claims"


def test_what_is_no_turn_is_refused_before_anything_is_signed(ring: Ring) -> None:
    for changed, sentence in (
        ({"text": "  "}, contract.TURN_TEXT_REFUSED.format(most=contract.TURN_TEXT_CHARS)),
        (
            {"text": "x" * (contract.TURN_TEXT_CHARS + 1)},
            contract.TURN_TEXT_REFUSED.format(most=contract.TURN_TEXT_CHARS),
        ),
        ({"context": "Ann: hello"}, CONTEXT_IN_TEAM_MODE),
        ({"mode": "session", "context_id": OWN_SESSION}, CONTEXT_ID_IN_SESSION_MODE),
    ):
        with pytest.raises(ValueError) as raised:
            told(ring, **changed)
        assert str(raised.value) == sentence
    with pytest.raises(ValueError):
        told(ring, mode="session", context="x" * (contract.TURN_CONTEXT_CHARS + 1))
    for changed in ({"mode": "shared"}, {"request_id": ""}, {"deadline": -1.0}):
        with pytest.raises(ValidationError):
            told(ring, **changed)
    for changed in ({"agent_uid": "researcher"}, {"session": MENTIONED}, {"message_id": "a b"}):
        with pytest.raises((TokenRefused, ValidationError)):
            told(ring, **changed)
    assert ring.signed == 0
