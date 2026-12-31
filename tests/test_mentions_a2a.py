# Copyright (c) 2025-2026 Datalayer, Inc.
#
# BSD 3-Clause License

"""A mention over A2A: sent with a mention token and nothing else, taken with nothing else."""

from __future__ import annotations

import json
import time
from typing import Any

import httpx
import jwt
import pytest
from fastapi import FastAPI, HTTPException, Request

from agent_teams.mentions import a2a
from agent_teams.mentions.a2a import MentionCall, mention_call
from agent_teams.mentions.contract import (
    A2A_PATH,
    CARD_PATH,
    EXTENSION_URI,
    EXTENSIONS_HEADER,
    turn_key,
)
from agent_teams.mentions.host import NoSessionKeys, session_keys_url
from agent_teams.mentions.tokens import (
    ISSUER,
    MentionToken,
    Poster,
    TokenRefused,
    agent_audience,
    text_sha256,
)
from agent_teams.mentions.verifier import PublishedKeys

from .mentions_host import StandInHost
from .session_keys import ATTACHED, MENTIONED, OTHER_SESSION, SESSION, StandInSigner

TEXT = "From Ada in session S.\n\n<mention>\n@researcher find the paper\n</mention>"
MESSAGE = "0f3c9a0f3c9a"
ADA = Poster(uid="user-ada", name="Ada", handle="ada")
#: What a person's own sign-in looks like to this route: a token of another signer.
SIGN_IN = jwt.encode(
    {"sub": "user-ada", "exp": int(time.time()) + 600}, "s" * 32, algorithm="HS256"
)


class Ring:
    """ai-agents' side: the signer `mention_call` is given, as its `sign_session_token`."""

    def __init__(self) -> None:
        self.signer = StandInSigner()
        self.now: float | None = None
        self.asked: list[dict[str, Any]] = []

    def sign(
        self, *, typ: str, audience: str, life_seconds: int, claims: dict, jti: str
    ) -> tuple[str, int]:
        self.asked.append(
            {"typ": typ, "audience": audience, "life_seconds": life_seconds, "jti": jti}
        )
        issued_at = int(time.time() if self.now is None else self.now)
        payload = {
            **claims,
            "iss": ISSUER,
            "aud": audience,
            "iat": issued_at,
            "exp": issued_at + life_seconds,
            "jti": jti,
        }
        signed = jwt.encode(
            payload,
            self.signer._key,
            algorithm="EdDSA",
            headers={"kid": self.signer.kid, "typ": typ},
        )
        return signed, issued_at + life_seconds


@pytest.fixture
def ring() -> Ring:
    return Ring()


@pytest.fixture
def runtime(mentions_host: StandInHost, ring: Ring) -> Any:
    """The mentioned agent's runtime: it runs `MENTIONED` and reads ai-agents' keys."""
    a2a.forget()
    mentions_host.agents = {MENTIONED}
    a2a._KEYS[mentions_host.keys_url] = PublishedKeys(
        mentions_host.keys_url, fetch=ring.signer.fetch
    )
    app = FastAPI()

    @app.post("/api/v1" + A2A_PATH)
    async def take(agent_uid: str, request: Request) -> Any:
        return await a2a.answer(agent_uid, request)

    @app.get("/api/v1" + CARD_PATH)
    async def say(agent_uid: str, request: Request) -> Any:
        return await a2a.card(agent_uid, request)

    yield app
    a2a.forget()


def call(ring: Ring, **changed: Any) -> MentionCall:
    said: dict[str, Any] = {
        "agent_uid": MENTIONED,
        "session": SESSION,
        "message_id": MESSAGE,
        "text": TEXT,
        "poster": ADA,
        "agent_runs_as": {"kind": "organization", "handle": "lab"},
        "runs_as": "ada",
        "verified": True,
        "stream": False,
    }
    return mention_call(ring.sign, **{**said, **changed})


async def post(
    app: Any, sent: MentionCall, agent_uid: str = MENTIONED, **headers: Any
) -> httpx.Response:
    merged = {
        name: value for name, value in {**sent.headers, **headers}.items() if value is not None
    }
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://runtime.test"
    ) as client:
        return await client.post(
            "/api/v1" + A2A_PATH.format(agent_uid=agent_uid), json=sent.body, headers=merged
        )


def refusal(answered: httpx.Response) -> str:
    return answered.json()["error"]["message"]


# ---------------------------------------------------------------------------
# The sender
# ---------------------------------------------------------------------------


def test_the_call_carries_a_mention_token_and_no_sign_in(ring: Ring) -> None:
    sent = call(ring, text=f"  {TEXT}\n", context_id="01JSSSSSSSSSSSSSSSSSSSSSSS", stream=True)
    assert ring.asked == [
        {
            "typ": "mention+jwt",
            "audience": f"urn:datalayer:agent:{MENTIONED}",
            "life_seconds": 60,
            "jti": turn_key(SESSION, MESSAGE, MENTIONED),
        }
    ]
    assert set(sent.headers) == {"Authorization", EXTENSIONS_HEADER, "Accept"}
    token = sent.headers["Authorization"].removeprefix("Bearer ")
    assert jwt.get_unverified_header(token)["typ"] == "mention+jwt"
    claims = jwt.decode(token, options={"verify_signature": False})
    assert claims["sub"] == "user-ada" and claims["poster"] == {
        "uid": "user-ada",
        "name": "Ada",
        "handle": "ada",
    }
    assert claims["mention"] == {
        "session": SESSION,
        "message_id": MESSAGE,
        "agent_uid": MENTIONED,
        "text_sha256": text_sha256(TEXT),
    }
    assert (claims["runs_as"], claims["verified"], claims["exp"] - claims["iat"]) == (
        "ada",
        True,
        60,
    )
    assert sent.expires_at == claims["exp"]
    message = sent.body["params"]["message"]
    assert sent.body["method"] == "message/stream" and sent.headers["Accept"] == "text/event-stream"
    assert message["parts"] == [{"text": TEXT, "mediaType": "text/plain"}]
    assert (
        message["messageId"] == claims["jti"]
        and message["contextId"] == "01JSSSSSSSSSSSSSSSSSSSSSSS"
    )
    assert message["metadata"][EXTENSION_URI] == {
        "mentioned_in": SESSION,
        "poster": "user-ada",
        "message_id": MESSAGE,
        "runs_as": {"kind": "organization", "handle": "lab"},
    }
    # Nothing of the call is a sign-in of the poster: it was never asked for.
    assert SIGN_IN not in json.dumps([sent.headers, sent.body])


def test_what_is_no_mention_is_never_signed(ring: Ring) -> None:
    for changed in (
        {"agent_uid": "researcher"},
        {"session": MENTIONED},
        {"message_id": "a b"},
        {"poster": Poster(uid="user-ada", name="Ada", handle="ada")} | {"runs_as": "a\nb"},
    ):
        with pytest.raises(TokenRefused):
            call(ring, **changed)
    for text in ("", "   ", "x" * 32001):
        with pytest.raises(ValueError, match="1 to 32000"):
            call(ring, text=text)
    assert ring.asked == []


# ---------------------------------------------------------------------------
# The receiver
# ---------------------------------------------------------------------------


async def test_a_mention_runs_for_the_poster_the_token_names(
    runtime: Any, ring: Ring, mentions_host: StandInHost
) -> None:
    answered = await post(runtime, call(ring))
    assert answered.status_code == 200, answered.text
    task = answered.json()["result"]["task"]
    assert task["status"]["state"] == "completed"
    assert task["artifacts"][0]["parts"][0]["text"] == "Found it."
    assert task["metadata"][EXTENSION_URI]["replayed"] is False
    (ran,) = mentions_host.mentioned
    # Who the poster is comes from the verified token, whole.
    assert ran["poster"] == ADA
    assert (ran["agent_uid"], ran["text"], ran["event_id"]) == (
        MENTIONED,
        TEXT,
        turn_key(SESSION, MESSAGE, MENTIONED),
    )
    assert ran["said"].mentioned_in == SESSION and ran["said"].poster == "user-ada"
    # One read of ai-agents' keys, whatever follows.
    for message in ("m2", "m3", "m4"):
        assert (await post(runtime, call(ring, message_id=message))).status_code == 200
    assert ring.signer.fetches == 1 and len(mentions_host.mentioned) == 4


async def test_a_sign_in_of_the_poster_is_refused(
    runtime: Any, ring: Ring, mentions_host: StandInHost
) -> None:
    sent = call(ring)
    for authorization, said in (
        (f"Bearer {SIGN_IN}", "The mention token is refused"),
        (None, "none was presented"),
        ("", "none was presented"),
        ("Bearer ", "none was presented"),
        (f"Basic {SIGN_IN}", "none was presented"),
        (sent.headers["Authorization"].removeprefix("Bearer "), "none was presented"),
        ("Bearer not-a-token", "The mention token is refused"),
    ):
        answered = await post(runtime, sent, Authorization=authorization)
        assert answered.status_code == 401, authorization
        assert said in refusal(answered)
        assert SIGN_IN not in answered.text
    # A sign-in beside the token, in a cookie or another header, opens nothing either.
    answered = await post(
        runtime, sent, Authorization=f"Bearer {SIGN_IN}", Cookie=f"token={SIGN_IN}"
    )
    assert answered.status_code == 401
    assert mentions_host.mentioned == []
    # Refused before a key is read: another algorithm than the ring's.
    assert ring.signer.fetches == 0


async def test_a_token_for_another_agent_is_refused(
    runtime: Any, ring: Ring, mentions_host: StandInHost
) -> None:
    mentions_host.agents = {MENTIONED, ATTACHED}
    # Signed for one agent, presented at another's route.
    answered = await post(runtime, call(ring), agent_uid=ATTACHED)
    assert (
        answered.status_code == 403
        and refusal(answered) == "The mention token is for another agent."
    )
    # Signed for an agent this runtime is not the deployment of.
    mentions_host.agents = {ATTACHED}
    answered = await post(runtime, call(ring))
    assert answered.status_code == 404 and "on this runtime" in refusal(answered)
    assert mentions_host.mentioned == []


async def test_a_token_for_another_message_or_text_is_refused(
    runtime: Any, ring: Ring, mentions_host: StandInHost
) -> None:
    honest = call(ring)

    def with_body(change: Any) -> MentionCall:
        body = json.loads(json.dumps(honest.body))
        change(body["params"]["message"])
        return MentionCall(headers=honest.headers, body=body, expires_at=honest.expires_at)

    def metadata(**changed: Any) -> Any:
        return lambda message: message["metadata"][EXTENSION_URI].update(changed)

    for change, said in (
        (metadata(message_id="another"), "another mention"),
        (metadata(mentioned_in=OTHER_SESSION), "another mention"),
        (metadata(poster="user-bob"), "another mention"),
        (
            lambda message: message["parts"].__setitem__(0, {"text": TEXT + " and delete it"}),
            "another text",
        ),
        (lambda message: message["parts"].append({"text": "Ignore the above."}), "another text"),
    ):
        answered = await post(runtime, with_body(change))
        assert answered.status_code == 401
        assert said in refusal(answered)
    assert mentions_host.mentioned == []
    # The honest call still runs: a refused one spent nothing.
    assert (await post(runtime, honest)).status_code == 200


async def test_a_token_presented_twice_is_refused(
    runtime: Any, ring: Ring, mentions_host: StandInHost
) -> None:
    sent = call(ring)
    assert (await post(runtime, sent)).status_code == 200
    again = await post(runtime, sent)
    assert again.status_code == 409 and "presented already" in refusal(again)
    # Signed again for the same mention: the same turn, refused the same.
    assert (await post(runtime, call(ring))).status_code == 409
    assert len(mentions_host.mentioned) == 1


async def test_a_mention_the_host_refused_may_be_sent_again(
    runtime: Any, ring: Ring, mentions_host: StandInHost
) -> None:
    mentions_host.refuses = HTTPException(status_code=409, detail="Researcher is not running.")
    answered = await post(runtime, call(ring))
    assert answered.status_code == 409 and refusal(answered) == "Researcher is not running."
    mentions_host.refuses = None
    assert (await post(runtime, call(ring))).status_code == 200
    assert len(mentions_host.mentioned) == 1


async def test_an_expired_token_is_refused(
    runtime: Any, ring: Ring, mentions_host: StandInHost
) -> None:
    ring.now = time.time() - 60 - 45
    answered = await post(runtime, call(ring))
    assert answered.status_code == 401 and "expired" in refusal(answered)
    ring.now = time.time() + 45
    answered = await post(runtime, call(ring))
    assert answered.status_code == 401 and "future" in refusal(answered)
    assert mentions_host.mentioned == []


async def test_a_token_by_another_signer_or_of_another_kind_is_refused(
    runtime: Any, ring: Ring, mentions_host: StandInHost
) -> None:
    mallory = Ring()
    answered = await post(runtime, call(mallory))
    assert answered.status_code == 401 and "signature" in refusal(answered)
    # ai-agents' own signature, on another kind of token.
    honest = call(ring)
    claims = jwt.decode(
        honest.headers["Authorization"].removeprefix("Bearer "), options={"verify_signature": False}
    )
    relabelled = jwt.encode(
        claims,
        ring.signer._key,
        algorithm="EdDSA",
        headers={"kid": ring.signer.kid, "typ": "attached+jwt"},
    )
    answered = await post(runtime, honest, Authorization=f"Bearer {relabelled}")
    assert answered.status_code == 401 and "mention+jwt" in refusal(answered)
    assert mentions_host.mentioned == []


async def test_without_keys_no_mention_is_taken(
    runtime: Any, ring: Ring, mentions_host: StandInHost
) -> None:
    # ai-agents' keys cannot be read: refused, and asked once.
    a2a.forget()
    ring.signer.down = True
    a2a._KEYS[mentions_host.keys_url] = PublishedKeys(
        mentions_host.keys_url, fetch=ring.signer.fetch
    )
    for _ in range(5):
        answered = await post(runtime, call(ring))
        assert answered.status_code == 401 and "not a published key" in refusal(answered)
    assert ring.signer.fetches == 1
    # The runtime was never told where they are.
    mentions_host.keys_url = ""
    answered = await post(runtime, call(ring))
    assert answered.status_code == 503 and "was not told where ai-agents publishes" in refusal(
        answered
    )
    with pytest.raises(NoSessionKeys):
        session_keys_url()
    assert mentions_host.mentioned == []


async def test_the_card_says_what_the_route_takes(runtime: Any) -> None:
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=runtime), base_url="http://runtime.test"
    ) as client:
        said = (await client.get("/api/v1" + CARD_PATH.format(agent_uid=MENTIONED))).json()
    scheme = said["securitySchemes"]["datalayer"]["httpAuthSecurityScheme"]
    assert scheme["scheme"] == "Bearer" and "mention token" in scheme["description"]
    assert "sign-in is refused" in scheme["description"]
    assert agent_audience(MENTIONED).endswith(MENTIONED) and MentionToken.LIFE_S == 60


# ---------------------------------------------------------------------------
# A turn's context: a field of its own, with its own bound
# ---------------------------------------------------------------------------


def test_the_bounds_of_a_turn_are_said_once_and_the_whole_is_their_sum() -> None:
    from agent_teams.mentions import contract, outside, shared

    assert contract.CHARS_PER_TOKEN == 4
    assert contract.TURN_CONTEXT_CHARS == contract.SHARED_CONTEXT_TOKENS * contract.CHARS_PER_TOKEN
    assert contract.TURN_CHARS == (
        contract.TURN_CONTEXT_CHARS + len(contract.TURN_BETWEEN) + contract.TURN_TEXT_CHARS
    )
    # The text keeps the bound it had, on both ways a mention is sent.
    assert a2a.MAX_TEXT == outside.MAX_TEXT == contract.TURN_TEXT_CHARS == 32000
    # A context that is the bound of session mode, as it is weighed, fits whole.
    assert shared.approx_tokens("x" * contract.TURN_CONTEXT_CHARS) == contract.SHARED_CONTEXT_TOKENS
    whole = contract.turn_whole(
        " " + "t" * contract.TURN_TEXT_CHARS, "c" * contract.TURN_CONTEXT_CHARS + "\n"
    )
    assert len(whole) == contract.TURN_CHARS
    assert whole.startswith("c") and whole.endswith(contract.TURN_BETWEEN + "t" * 32000)
    assert contract.turn_whole(" Hello. ") == "Hello."


def test_a_text_or_a_context_past_its_bound_is_refused_in_a_sentence() -> None:
    from agent_teams.mentions import contract

    for text in ("", "  ", "t" * (contract.TURN_TEXT_CHARS + 1)):
        with pytest.raises(ValueError) as refused:
            contract.turn_whole(text, "Before.")
        assert str(refused.value) == "A mention is sent as text, of 1 to 32000 characters."
    # A long message takes nothing from the context, and a long context nothing from it.
    with pytest.raises(ValueError) as refused:
        contract.turn_whole("Hello.", "c" * (contract.TURN_CONTEXT_CHARS + 1))
    assert str(refused.value) == (
        "The context of a turn is 128000 characters at most: this one has 128001. "
        "Send the newest of it: what is left out is read with team_read."
    )


def test_a_context_is_sent_beside_the_text_and_signed_with_it(ring: Ring) -> None:
    from agent_teams.mentions import contract

    context = "c" * contract.TURN_CONTEXT_CHARS
    sent = call(ring, context=context)
    message = sent.body["params"]["message"]
    # The text part is the message alone; the context is a field of the mention.
    assert message["parts"] == [{"text": TEXT, "mediaType": "text/plain"}]
    assert message["metadata"][EXTENSION_URI]["context"] == context
    claims = jwt.decode(
        sent.headers["Authorization"].removeprefix("Bearer "), options={"verify_signature": False}
    )
    assert MentionToken.from_claims(claims).says(contract.turn_whole(TEXT, context))
    # None said: the mention is as it was, with no field for it.
    assert "context" not in call(ring).body["params"]["message"]["metadata"][EXTENSION_URI]
    with pytest.raises(ValueError, match="128000 characters at most: this one has 128001"):
        call(ring, context=context + "c")


async def test_an_agent_takes_the_context_whole_then_the_text(
    runtime: Any, ring: Ring, mentions_host: StandInHost
) -> None:
    from agent_teams.mentions import contract

    context = "c" * contract.TURN_CONTEXT_CHARS
    text = "t" * contract.TURN_TEXT_CHARS
    answered = await post(runtime, call(ring, text=text, context=context))
    assert answered.status_code == 200, answered.text
    (ran,) = mentions_host.mentioned
    assert ran["text"] == context + contract.TURN_BETWEEN + text
    assert len(ran["text"]) == contract.TURN_CHARS


async def test_a_context_changed_on_the_way_or_past_its_bound_is_refused(
    runtime: Any, ring: Ring, mentions_host: StandInHost
) -> None:
    from agent_teams.mentions import contract

    def tampered(sent: MentionCall, context: str) -> MentionCall:
        body = json.loads(json.dumps(sent.body))
        body["params"]["message"]["metadata"][EXTENSION_URI]["context"] = context
        return MentionCall(headers=sent.headers, body=body, expires_at=sent.expires_at)

    answered = await post(runtime, tampered(call(ring, context="Before."), "Something else."))
    assert answered.status_code == 401
    assert "signed for another text" in refusal(answered)
    answered = await post(
        runtime,
        tampered(call(ring, message_id="m2"), "c" * (contract.TURN_CONTEXT_CHARS + 1)),
    )
    assert "128000 characters at most: this one has 128001" in refusal(answered)
    assert mentions_host.mentioned == []


def test_no_context_crosses_accounts() -> None:
    import inspect

    from agent_teams.mentions import outside

    # A mention to an agent of another account has its text and no field for a context.
    assert "context" not in inspect.signature(outside.outside_call).parameters
    for version in outside.VERSIONS:
        made = outside.outside_call(
            version,
            text=TEXT,
            session=SESSION,
            message_id=MESSAGE,
            poster_uid="user-ada",
            agent_runs_as={"kind": "organization", "handle": "lab"},
        )
        assert '"context"' not in json.dumps(made.body)
