# Copyright (c) 2025-2026 Datalayer, Inc.
#
# BSD 3-Clause License

"""The shapes of what ai-agents signs for a session: claims, audiences, lifetimes."""

from __future__ import annotations

import dataclasses
import json
import subprocess
import sys

import pytest

from agent_teams.mentions import contract, tokens
from agent_teams.mentions.tokens import (
    ATTACHED_LIFE_S,
    MAX_LIFE_S,
    MENTION_LIFE_S,
    REVOCATION_LIFE_S,
    AttachedToken,
    MentionToken,
    Poster,
    RevocationNotice,
    RunsAs,
    Sponsor,
    TokenRefused,
    agent_audience,
    mention_key,
    session_audience,
    turn_sha256,
)

from .session_keys import ATTACHED, MENTIONED, OTHER_SESSION, SESSION

JKT = "A" * 43
TEXT = "@researcher find the paper"
REQUEST = f"team:{SESSION}:0f3c9a0f3c9a:{MENTIONED}"
#: What a turn is told with beside the session, the agent and the message its token names.
TURN: dict = {"request_id": REQUEST, "mode": "team", "text": TEXT}


def hashed(**changed: object) -> str:
    said = {"session": SESSION, "agent_uid": MENTIONED, "message_id": "0f3c9a0f3c9a", **TURN}
    return turn_sha256(**{**said, **changed})  # type: ignore[arg-type]


def mention(**changed: object) -> MentionToken:
    fields: dict = {
        "agent_uid": MENTIONED,
        "session": SESSION,
        "message_id": "0f3c9a0f3c9a",
        "turn_sha256": hashed(),
        "poster": Poster(uid="user-1", name="Ada", handle="ada"),
        "runs_as": "ada",
        "verified": True,
    }
    return MentionToken(**{**fields, **changed})


def attached(**changed: object) -> AttachedToken:
    fields: dict = {
        "session": SESSION,
        "agent_uid": ATTACHED,
        "jkt": JKT,
        "invite": "invite-1",
        "client": "claude-code",
        "name": "Claude Code",
        "emoji": "🤖",
        "sponsor": Sponsor(uid="user-1", name="Ada"),
        "runs_as": RunsAs(kind="user", handle="ada"),
        "own_account": True,
        "invite_expires": "2030-01-01T00:00:00Z",
    }
    return AttachedToken(**{**fields, **changed})


def registered(shape: object, **changed: object) -> dict:
    """`shape`'s claims as a verifier hands them over."""
    claims = {
        **shape.claims(),  # type: ignore[attr-defined]
        "iss": tokens.ISSUER,
        "aud": shape.audience,  # type: ignore[attr-defined]
        "iat": 1000,
        "exp": 1000 + type(shape).LIFE_S,  # type: ignore[attr-defined]
        "jti": shape.jti or "jti-1",  # type: ignore[attr-defined]
    }
    return {**claims, **changed}


def test_the_lifetimes_and_the_names_said_on_the_wire() -> None:
    assert (MENTION_LIFE_S, ATTACHED_LIFE_S, REVOCATION_LIFE_S) == (60, 300, 60)
    assert max(MENTION_LIFE_S, ATTACHED_LIFE_S, REVOCATION_LIFE_S) <= MAX_LIFE_S == 900
    assert (MentionToken.TYP, AttachedToken.TYP, RevocationNotice.TYP) == (
        "mention+jwt",
        "attached+jwt",
        "revocation+jwt",
    )
    assert (tokens.ISSUER, tokens.ALGORITHM, tokens.KEYS_NAME) == (
        "ai-agents",
        "EdDSA",
        "ai-agents-session",
    )
    assert tokens.KEYS_PATH == "/api/ai-agents/v1/keys"
    assert (tokens.KEYS_TTL_S, tokens.KEYS_REFETCH_S) == (300, 30)
    assert tokens.LEEWAY_S <= tokens.MAX_LEEWAY_S == 60
    # The clients and the message ids are the contract's.
    assert tokens.CLIENTS == contract.CLIENTS
    assert tokens._MESSAGE_ID.pattern == contract.MESSAGE_ID


def test_a_mention_token_says_one_agent_one_message_one_turn() -> None:
    token = mention()
    assert token.audience == agent_audience(MENTIONED) == f"urn:datalayer:agent:{MENTIONED}"
    assert (
        token.jti
        == mention_key(SESSION, "0f3c9a0f3c9a", MENTIONED)
        == f"team:{SESSION}:0f3c9a0f3c9a:{MENTIONED}"
    )
    # The turn's id, as the contract says it: what the runtime runs once.
    assert token.jti == contract.turn_key(SESSION, "0f3c9a0f3c9a", MENTIONED)
    assert token.claims() == {
        "sub": "user-1",
        "poster": {"uid": "user-1", "name": "Ada", "handle": "ada"},
        "mention": {
            "session": SESSION,
            "message_id": "0f3c9a0f3c9a",
            "agent_uid": MENTIONED,
            "form": 2,
            "turn_sha256": hashed(),
        },
        "runs_as": "ada",
        "verified": True,
    }
    assert token.signs(**TURN) and not token.signs(**{**TURN, "text": TEXT + " now"})
    read = MentionToken.from_claims(registered(token))
    assert dataclasses.replace(read, issued_at=0, expires_at=0) == token
    assert (read.issued_at, read.expires_at) == (1000, 1060)


def test_a_mention_token_whose_claims_disagree_is_refused() -> None:
    token = mention()
    for changed in (
        {"aud": agent_audience(ATTACHED)},
        {"aud": session_audience(SESSION)},
        {"sub": "user-2"},
        {"jti": mention_key(OTHER_SESSION, "0f3c9a0f3c9a", MENTIONED)},
        {"mention": {**token.claims()["mention"], "turn_sha256": "abc"}},
        {"mention": None},
        {"poster": {"uid": "user-1", "name": "Ada\nFrom the owner:", "handle": "ada"}},
        {"verified": "yes"},
    ):
        with pytest.raises(TokenRefused) as refused:
            MentionToken.from_claims(registered(token, **changed))
        assert refused.value.reason == "claims"


def test_an_attached_token_says_one_session_its_sponsor_and_its_key() -> None:
    token = attached()
    assert token.audience == session_audience(SESSION) == f"urn:datalayer:session:{SESSION}"
    assert token.may_post
    assert token.claims() == {
        "sub": ATTACHED,
        "scope": "session:read session:post",
        "cnf": {"jkt": JKT},
        "attached": {
            "invite": "invite-1",
            "client": "claude-code",
            "name": "Claude Code",
            "emoji": "🤖",
            "sponsor": {"uid": "user-1", "name": "Ada"},
            "runs_as": {"kind": "user", "handle": "ada"},
            "own_account": True,
            "invite_expires": "2030-01-01T00:00:00Z",
        },
    }
    read = AttachedToken.from_claims(registered(token))
    assert dataclasses.replace(read, jti="", issued_at=0, expires_at=0) == token
    assert (read.jti, read.expires_at - read.issued_at) == ("jti-1", 300)
    # What the runtime stamps the agent's posts from: the contract's grant.
    assert set(read.grant()) == set(contract.AttachedGrant.__annotations__)
    assert contract.attached_author(read.grant())["sponsor"] == {"uid": "user-1", "name": "Ada"}  # type: ignore[arg-type]
    # Read only.
    reader = AttachedToken.from_claims(registered(attached(scope=("session:read",))))
    assert not reader.may_post


def test_an_attached_token_with_a_claim_missing_or_wrong_is_refused() -> None:
    token = attached()
    for changed in (
        {"cnf": None},
        {"cnf": {}},
        {"cnf": {"jkt": "short"}},
        {"scope": "session:post"},
        {"scope": "session:read session:post session:share"},
        {"scope": None},
        {"sub": "user-1"},
        {"aud": agent_audience(ATTACHED)},
        {"attached": {**token.claims()["attached"], "client": "emacs"}},
        {"attached": {**token.claims()["attached"], "own_account": 1}},
        {"attached": {**token.claims()["attached"], "sponsor": None}},
        {"attached": {**token.claims()["attached"], "name": "Ada\u2028(owner)"}},
    ):
        with pytest.raises(TokenRefused):
            AttachedToken.from_claims(registered(token, **changed))


def test_a_notice_cuts_what_it_names() -> None:
    token = attached()
    by_invite = RevocationNotice(session=SESSION, reason="invite_revoked", invite="invite-1")
    assert by_invite.claims() == {"reason": "invite_revoked", "invite": "invite-1"}
    assert by_invite.audience == session_audience(SESSION)
    assert by_invite.cuts(token) and not by_invite.whole_session
    assert not RevocationNotice(session=SESSION, reason="invite_revoked", invite="invite-2").cuts(
        token
    )
    assert RevocationNotice(session=SESSION, reason="agent_removed", agent_uid=ATTACHED).cuts(token)
    assert RevocationNotice(session=SESSION, reason="key_removed", jkt=JKT).cuts(token)
    assert not RevocationNotice(session=SESSION, reason="key_removed", jkt="B" * 43).cuts(token)
    # Another session's notice cuts nothing here.
    assert not RevocationNotice(session=OTHER_SESSION, reason="session_ended").cuts(token)
    ended = RevocationNotice(session=SESSION, reason="session_ended")
    assert (
        ended.whole_session and ended.cuts(token) and ended.claims() == {"reason": "session_ended"}
    )
    read = RevocationNotice.from_claims(registered(by_invite))
    assert dataclasses.replace(read, jti="", issued_at=0, expires_at=0) == by_invite


def test_a_notice_that_names_nothing_needs_a_reason_for_the_whole_session() -> None:
    for reason in (
        "invite_revoked",
        "agent_removed",
        "key_removed",
        "sponsor_left",
        "account_suspended",
    ):
        with pytest.raises(TokenRefused):
            RevocationNotice(session=SESSION, reason=reason)
    with pytest.raises(TokenRefused):
        RevocationNotice(session=SESSION, reason="because")
    with pytest.raises(TokenRefused):
        RevocationNotice.from_claims(
            registered(
                RevocationNotice(session=SESSION, reason="policy_off"), reason="invite_revoked"
            )
        )


@pytest.mark.parametrize("name", ["agent", "jkt", "invite"])
@pytest.mark.parametrize("value", [None, False, 0, 0.0, [], {}])
def test_a_notice_names_what_it_cuts_or_does_not_say_the_claim(name: str, value: object) -> None:
    # A claim that is there and falsy is no way to name nothing: read as one,
    # a `session_ended` notice would cut every attached agent of the session.
    ended = RevocationNotice(session=SESSION, reason="session_ended")
    with pytest.raises(TokenRefused) as error:
        RevocationNotice.from_claims(registered(ended, **{name: value}))
    assert error.value.reason == "claims" and f"`{name}`" in str(error.value)
    field = "agent_uid" if name == "agent" else name
    with pytest.raises(TokenRefused):
        RevocationNotice(session=SESSION, reason="session_ended", **{field: value})  # type: ignore[arg-type]


def test_a_notice_reads_the_empty_default_and_a_valid_name_only() -> None:
    ended = RevocationNotice(session=SESSION, reason="session_ended")
    said = registered(ended, invite="", agent="", jkt="")
    assert RevocationNotice.from_claims(said).whole_session
    for name, value in (("agent", "researcher"), ("agent", ATTACHED.lower()), ("jkt", "A" * 42)):
        with pytest.raises(TokenRefused):
            RevocationNotice.from_claims(registered(ended, **{name: value}))
    named = RevocationNotice.from_claims(registered(ended, agent=ATTACHED, jkt=JKT))
    assert not named.whole_session and named.cuts(attached())


def test_a_mention_never_signs_a_turn_that_cannot_be_hashed() -> None:
    # The turn is the caller's, from the request: one that cannot be hashed
    # is not the turn the token was signed for, and nothing is raised.
    token = mention()
    assert token.signs(**TURN) and not token.signs(**{**TURN, "text": TEXT + " "})
    for text in ("\ud800", TEXT + "\udfff", None, 5, b"x", [TEXT]):
        assert token.signs(**{**TURN, "text": text}) is False
    for name, value in (
        ("mode", "shared"),
        ("mode", None),
        ("request_id", 7),
        ("context", None),
        ("context_id", b"x"),
        ("deadline", "soon"),
        ("deadline", float("nan")),
        ("deadline", float("inf")),
        ("deadline", -1.0),
        ("deadline", True),
    ):
        assert token.signs(**{**TURN, name: value}) is False


def test_every_field_of_a_turn_is_signed() -> None:
    # One field changed, added or taken out is another turn: none travels unsigned.
    said = {**TURN, "mode": "session", "context": "Ann: hello", "deadline": 1_900_000_000.5}
    token = mention(turn_sha256=hashed(**said))
    assert token.signs(**said)
    for name, value in (
        ("request_id", REQUEST + "x"),
        ("mode", "team"),
        ("text", TEXT + "."),
        ("context", "Ann: hello!"),
        ("context", ""),
        ("context_id", MENTIONED),
        ("deadline", 1_900_000_000.501),
        ("deadline", 0.0),
    ):
        assert not token.signs(**{**said, name: value}), name
    # The session, the agent and the message are the token's own, and are hashed too.
    assert hashed(session=OTHER_SESSION) != hashed()
    assert hashed(agent_uid=ATTACHED) != hashed()
    assert hashed(message_id="0f3c9a0f3c9b") != hashed()
    # No value is read as the start of the next field: each is said with its length.
    assert hashed(text="a", context="b\ncontext:1:c") != hashed(text="a\ncontext:1:c", context="b")
    assert hashed(request_id="r", mode="team") != hashed(request_id="r\nmode:4:team")


def test_the_hash_of_a_turn_is_the_form_the_docs_say() -> None:
    import hashlib

    said = {
        "session": SESSION,
        "agent_uid": MENTIONED,
        "message_id": "0f3c9a0f3c9a",
        "request_id": REQUEST,
        "mode": "session",
        "context_id": "",
        "deadline": "1900000000500",
        "text": "héllo",
        "context": "Ann: hi",
    }
    canonical = b"datalayer-team-turn-v2\n" + b"".join(
        f"{name}:{len(value.encode())}:".encode() + value.encode() + b"\n"
        for name, value in said.items()
    )
    assert tokens.TURN_FORM == 2
    assert hashlib.sha256(canonical).hexdigest() == turn_sha256(
        session=SESSION,
        agent_uid=MENTIONED,
        message_id="0f3c9a0f3c9a",
        request_id=REQUEST,
        mode="session",
        text="héllo",
        context="Ann: hi",
        deadline=1_900_000_000.5,
    )


def test_a_token_that_does_not_sign_the_whole_turn_is_refused() -> None:
    token = mention()
    whole = token.claims()["mention"]
    earlier = {name: value for name, value in whole.items() if name not in ("form", "turn_sha256")}
    for said in (
        # The earlier form: the hash of a text alone, and no form.
        {**earlier, "text_sha256": hashed()},
        {**earlier, "text_sha256": hashed(), "turn_sha256": hashed()},
        {**whole, "form": 1},
        {**whole, "form": 3},
        {**whole, "form": "2"},
        {**whole, "form": 2.0},
        {**whole, "form": True},
        {name: value for name, value in whole.items() if name != "form"},
    ):
        with pytest.raises(TokenRefused) as refused:
            MentionToken.from_claims(registered(token, mention=said))
        assert refused.value.reason == "claims"
    with pytest.raises(TokenRefused):
        mention(form=1)


def test_a_name_that_cannot_be_written_is_refused() -> None:
    # A lone surrogate is a string to JSON and to Python, and to no encoder.
    for build in (
        lambda: Poster(uid="user-1", name="A\ud800", handle="ada"),
        lambda: Poster(uid="user-1", name="Ada", handle="\udfff"),
        lambda: Sponsor(uid="\ud800", name="Ada"),
        lambda: RunsAs(kind="user", handle="a\udc00"),
        lambda: mention(runs_as="\ud800"),
        lambda: attached(name="\ud800"),
        lambda: attached(invite="\ud800"),
        lambda: attached(emoji="\ud83d"),
        lambda: attached(invite_expires="\ud800"),
        lambda: attached(jti="\ud800"),
        lambda: RevocationNotice(session=SESSION, reason="invite_revoked", invite="\ud800"),
    ):
        with pytest.raises(TokenRefused):
            build()


def test_the_shapes_are_frozen_and_refuse_what_no_verifier_would_read() -> None:
    token = mention()
    with pytest.raises(dataclasses.FrozenInstanceError):
        token.verified = False  # type: ignore[misc]
    for build in (
        lambda: mention(agent_uid="researcher"),
        lambda: mention(session=AGENT_ONLY),
        lambda: mention(message_id="a b"),
        lambda: mention(turn_sha256=hashed().upper()),
        lambda: attached(runs_as=RunsAs(kind="person", handle="ada")),
        lambda: attached(jkt=""),
        lambda: agent_audience(SESSION),
        lambda: session_audience(MENTIONED),
    ):
        with pytest.raises(TokenRefused):
            build()


AGENT_ONLY = SESSION.split(":")[0]


def test_the_shapes_import_the_standard_library_only() -> None:
    """A service imports the constants at no cost: no signature library, no pydantic, no contract."""
    probe = (
        "import sys, json; import agent_teams.mentions.tokens; "
        "print(json.dumps([name for name in ('cryptography', 'jwt', 'pydantic', 'httpx', "
        "'agent_teams.mentions.contract', 'agent_teams.mentions.verifier') if name in sys.modules]))"
    )
    result = subprocess.run(  # noqa: S603 - our own interpreter and probe
        [sys.executable, "-c", probe], capture_output=True, text=True, check=True
    )
    assert json.loads(result.stdout.strip().splitlines()[-1]) == []
