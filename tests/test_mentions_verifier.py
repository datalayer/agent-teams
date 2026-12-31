# Copyright (c) 2025-2026 Datalayer, Inc.
#
# BSD 3-Clause License

"""A session token verified where it is presented: what is read, what is refused, what it costs."""

from __future__ import annotations

import asyncio
import gzip
import hashlib
import hmac
import http.server
import json
import subprocess
import sys
import threading
import time
from typing import Any

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from agent_teams.mentions.tokens import (
    ISSUER,
    KEYS_NAME,
    AttachedToken,
    MentionToken,
    RevocationNotice,
    TokenRefused,
    agent_audience,
    session_audience,
)
from agent_teams.mentions.verifier import PublishedKeys, verify, verify_async

from .session_keys import ATTACHED, MENTIONED, OTHER_SESSION, SESSION, StandInSigner, b64, part
from .test_mentions_tokens import TURN, attached, mention

URL = "https://ai-agents.test/api/ai-agents/v1/keys"


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def signer() -> StandInSigner:
    return StandInSigner()


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def keys(signer: StandInSigner, clock: Clock) -> PublishedKeys:
    return PublishedKeys(URL, fetch=signer.fetch, clock=clock)


def refused(token: str, shape: Any, keys: PublishedKeys, audience: str, **options: Any) -> str:
    with pytest.raises(TokenRefused) as error:
        verify(token, shape, keys=keys, audience=audience, **options)
    return error.value.reason


# ---------------------------------------------------------------------------
# Read
# ---------------------------------------------------------------------------


def test_tokens_signed_as_ai_agents_signs_them_are_read(
    signer: StandInSigner, keys: PublishedKeys
) -> None:
    token = signer.sign(mention())
    # The header ai-agents writes: EdDSA, the ring's kid, the kind.
    assert jwt.get_unverified_header(token) == {
        "alg": "EdDSA",
        "typ": "mention+jwt",
        "kid": "ai-agents-session-v1",
    }
    read = verify(token, MentionToken, keys=keys, audience=agent_audience(MENTIONED))
    assert (read.poster.uid, read.agent_uid, read.session) == ("user-1", MENTIONED, SESSION)
    assert read.signs(**TURN) and read.expires_at - read.issued_at == 60
    assert read.jti == f"team:{SESSION}:0f3c9a0f3c9a:{MENTIONED}"

    joined = verify(
        signer.sign(attached()), AttachedToken, keys=keys, audience=session_audience(SESSION)
    )
    assert (joined.agent_uid, joined.sponsor.name, joined.may_post) == (ATTACHED, "Ada", True)
    assert joined.jti and joined.expires_at - joined.issued_at == 300

    notice = RevocationNotice(session=SESSION, reason="invite_revoked", invite="invite-1")
    cut = verify(
        signer.sign(notice), RevocationNotice, keys=keys, audience=session_audience(SESSION)
    )
    assert cut.cuts(joined) and cut.reason == "invite_revoked"
    assert signer.fetches == 1


def test_a_thousand_verifications_make_one_key_read(
    signer: StandInSigner, keys: PublishedKeys
) -> None:
    token = signer.sign(mention())
    for _ in range(1000):
        verify(token, MentionToken, keys=keys, audience=agent_audience(MENTIONED))
    assert (signer.fetches, keys.reads) == (1, 1)


# ---------------------------------------------------------------------------
# Refused: the key, the algorithm, the header
# ---------------------------------------------------------------------------


def test_a_token_signed_by_another_key_is_refused(
    signer: StandInSigner, keys: PublishedKeys
) -> None:
    other = StandInSigner()  # the same kid, another key pair
    token = other.sign(mention())
    assert refused(token, MentionToken, keys, agent_audience(MENTIONED)) == "signature"
    # A signature over other claims: the payload swapped under an honest signature.
    head, _, signature = signer.sign(mention()).split(".")
    swapped = f"{head}.{part(signer.claims(mention(runs_as='mallory')))}.{signature}"
    assert refused(swapped, MentionToken, keys, agent_audience(MENTIONED)) == "signature"


@pytest.mark.parametrize(
    "algorithm", ["none", "None", "HS256", "HS512", "RS256", "ES256", "EdDSA ", None]
)
def test_only_eddsa_is_read(signer: StandInSigner, keys: PublishedKeys, algorithm: Any) -> None:
    header = {"alg": algorithm, "kid": signer.kid, "typ": "mention+jwt"}
    token = signer.forged(header, signer.claims(mention()))
    assert refused(token, MentionToken, keys, agent_audience(MENTIONED)) == "algorithm"
    # Refused before any key is looked up.
    assert signer.fetches == 0


def test_none_and_the_public_key_as_a_secret_are_refused(
    signer: StandInSigner, keys: PublishedKeys
) -> None:
    claims = signer.claims(mention())
    audience = agent_audience(MENTIONED)
    unsigned = f"{part({'alg': 'none', 'kid': signer.kid, 'typ': 'mention+jwt'})}.{part(claims)}."
    assert refused(unsigned, MentionToken, keys, audience) == "malformed"
    # HS256 with the published public key as its secret, said as HS256 and said as EdDSA.
    for algorithm, reason in (("HS256", "algorithm"), ("EdDSA", "malformed")):
        signed = (
            f"{part({'alg': algorithm, 'kid': signer.kid, 'typ': 'mention+jwt'})}.{part(claims)}"
        )
        mac = hmac.new(signer.public_bytes(), signed.encode(), hashlib.sha256).digest()
        assert refused(f"{signed}.{b64(mac)}", MentionToken, keys, audience) == reason
        padded = f"{signed}.{b64(mac + mac)}"
        longer = "algorithm" if algorithm == "HS256" else "signature"
        assert refused(padded, MentionToken, keys, audience) == longer


@pytest.mark.parametrize("member", ["jwk", "jku", "x5u", "x5c", "x5t", "crit"])
def test_a_header_naming_its_own_key_is_refused(
    signer: StandInSigner, keys: PublishedKeys, member: str
) -> None:
    mallory = StandInSigner()
    header = {"alg": "EdDSA", "kid": signer.kid, "typ": "mention+jwt", member: mallory.jwk()}
    for token in (
        mallory.forged(header, mallory.claims(mention())),
        # Even by the right key: the member is never followed, and never tolerated.
        signer.forged(header, signer.claims(mention())),
    ):
        assert refused(token, MentionToken, keys, agent_audience(MENTIONED)) == "header"
    assert signer.fetches == 0


@pytest.mark.parametrize(
    "token",
    ["", "a.b", "a.b.c.d", "é.b.c", "a.b.c", "..", "a" * 9000, None, 5, b"a.b.c"],
)
def test_what_is_not_a_token_is_refused(keys: PublishedKeys, token: Any) -> None:
    assert refused(token, MentionToken, keys, agent_audience(MENTIONED)) == "malformed"


def test_a_kid_missing_or_not_of_the_ring_costs_no_read(
    signer: StandInSigner, keys: PublishedKeys
) -> None:
    claims = signer.claims(mention())
    for kid in (
        None,
        "",
        "iam-v1",
        "ai-agents-host-v1",
        f"{KEYS_NAME}-v0",
        f"{KEYS_NAME}-v1x",
        f"x{KEYS_NAME}-v1",
        1,
    ):
        header = {"alg": "EdDSA", "typ": "mention+jwt", **({} if kid is None else {"kid": kid})}
        assert (
            refused(signer.forged(header, claims), MentionToken, keys, agent_audience(MENTIONED))
            == "key"
        )
    assert signer.fetches == 0


# ---------------------------------------------------------------------------
# Refused: the claims
# ---------------------------------------------------------------------------


def test_another_audience_is_refused(signer: StandInSigner, keys: PublishedKeys) -> None:
    assert (
        refused(signer.sign(mention()), MentionToken, keys, agent_audience(ATTACHED)) == "audience"
    )
    token = signer.sign(attached())
    assert refused(token, AttachedToken, keys, session_audience(OTHER_SESSION)) == "audience"


def test_an_audience_as_a_list_is_refused(signer: StandInSigner, keys: PublishedKeys) -> None:
    audience = agent_audience(MENTIONED)
    for listed in ([audience], [audience, agent_audience(ATTACHED)], None, ""):
        token = signer.forged(
            {"alg": "EdDSA", "kid": signer.kid, "typ": "mention+jwt"},
            {**signer.claims(mention()), "aud": listed},
        )
        assert refused(token, MentionToken, keys, audience) == "audience"


def test_another_issuer_is_refused(signer: StandInSigner, keys: PublishedKeys) -> None:
    for issuer in ("iam", None, [ISSUER]):
        token = signer.forged(
            {"alg": "EdDSA", "kid": signer.kid, "typ": "mention+jwt"},
            {**signer.claims(mention()), "iss": issuer},
        )
        assert refused(token, MentionToken, keys, agent_audience(MENTIONED)) == "issuer"


def test_a_token_of_one_kind_is_never_read_as_another(
    signer: StandInSigner, keys: PublishedKeys
) -> None:
    session = session_audience(SESSION)
    joined = signer.sign(attached())
    notice = signer.sign(RevocationNotice(session=SESSION, reason="session_ended"))
    # The same audience, the same key: only the kind differs.
    assert refused(joined, RevocationNotice, keys, session) == "type"
    assert refused(notice, AttachedToken, keys, session) == "type"
    assert refused(signer.sign(mention()), AttachedToken, keys, agent_audience(MENTIONED)) == "type"
    # A kind said in the header that the claims are not.
    relabelled = signer.forged(
        {"alg": "EdDSA", "kid": signer.kid, "typ": "attached+jwt"},
        signer.claims(RevocationNotice(session=SESSION, reason="session_ended")),
    )
    assert refused(relabelled, AttachedToken, keys, session) == "claims"
    # No kind, or one in other letters.
    for typ in (None, "JWT", "MENTION+JWT", "application/mention+jwt"):
        header = {"alg": "EdDSA", "kid": signer.kid, **({} if typ is None else {"typ": typ})}
        token = signer.forged(header, signer.claims(mention()))
        assert refused(token, MentionToken, keys, agent_audience(MENTIONED)) == "type"


def test_expired_and_from_the_future(signer: StandInSigner, keys: PublishedKeys) -> None:
    audience = agent_audience(MENTIONED)
    now = time.time()
    # Within the leeway, on both sides.
    verify(signer.sign(mention(), now=now - 60 - 20), MentionToken, keys=keys, audience=audience)
    verify(signer.sign(mention(), now=now + 20), MentionToken, keys=keys, audience=audience)
    assert (
        refused(signer.sign(mention(), now=now - 60 - 40), MentionToken, keys, audience)
        == "expired"
    )
    assert refused(signer.sign(mention(), now=now + 40), MentionToken, keys, audience) == "not_yet"
    # The caller's clock and its leeway.
    token = signer.sign(mention(), now=5000)
    assert (
        verify(token, MentionToken, keys=keys, audience=audience, now=5059, leeway=0).issued_at
        == 5000
    )
    assert refused(token, MentionToken, keys, audience, now=5060, leeway=0) == "expired"
    assert refused(token, MentionToken, keys, audience, now=4999, leeway=0) == "not_yet"
    assert (
        refused(signer.sign(mention(), now=5000, nbf=5100), MentionToken, keys, audience, now=5001)
        == "not_yet"
    )


def test_the_leeway_is_bounded(signer: StandInSigner, keys: PublishedKeys) -> None:
    token = signer.sign(mention())
    for leeway in (61, 3600, -1):
        with pytest.raises(ValueError, match="leeway"):
            verify(
                token, MentionToken, keys=keys, audience=agent_audience(MENTIONED), leeway=leeway
            )
    for audience in ("", None, [agent_audience(MENTIONED)]):
        with pytest.raises(ValueError, match="audience"):
            verify(token, MentionToken, keys=keys, audience=audience)  # type: ignore[arg-type]


def test_a_life_too_long_is_refused(signer: StandInSigner, keys: PublishedKeys) -> None:
    audience = agent_audience(MENTIONED)
    # Longer than a mention token's, though within what the ring signs.
    assert refused(signer.sign(mention(), life=61), MentionToken, keys, audience) == "life"
    assert refused(signer.sign(mention(), life=900), MentionToken, keys, audience) == "life"
    assert refused(signer.sign(mention(), life=0), MentionToken, keys, audience) == "life"
    assert refused(signer.sign(mention(), life=-5), MentionToken, keys, audience) == "life"
    session = session_audience(SESSION)
    verify(signer.sign(attached(), life=300), AttachedToken, keys=keys, audience=session)
    assert refused(signer.sign(attached(), life=301), AttachedToken, keys, session) == "life"


def test_a_required_claim_missing_is_refused(signer: StandInSigner, keys: PublishedKeys) -> None:
    session = session_audience(SESSION)
    header = {"alg": "EdDSA", "kid": signer.kid, "typ": "attached+jwt"}
    for name, value, reason in (
        ("jti", None, "claims"),
        ("jti", "", "claims"),
        ("jti", 7, "claims"),
        ("jti", "j" * 513, "claims"),
        ("exp", None, "claims"),
        ("iat", None, "claims"),
        ("exp", "soon", "claims"),
        ("iat", True, "claims"),
        ("iss", None, "issuer"),
        ("aud", None, "audience"),
        ("cnf", None, "claims"),
        ("sub", None, "claims"),
    ):
        claims = {**signer.claims(attached()), name: value}
        if value is None:
            del claims[name]
        assert refused(signer.forged(header, claims), AttachedToken, keys, session) == reason, name
    # A time that is not a finite number.
    claims = signer.claims(attached())
    payload = json.dumps(claims).replace(f'"exp": {claims["exp"]}', '"exp": NaN')
    signed = f"{part(header)}.{b64(payload.encode())}"
    token = f"{signed}.{b64(signer._key.sign(signed.encode()))}"
    assert refused(token, AttachedToken, keys, session) == "claims"


def test_a_time_no_clock_can_say_is_refused(signer: StandInSigner, keys: PublishedKeys) -> None:
    session = session_audience(SESSION)
    header = {"alg": "EdDSA", "kid": signer.kid, "typ": "attached+jwt"}
    base = signer.claims(attached())
    huge = 10**400  # 401 digits: an integer to JSON, a number no float holds
    for changed, reason in (
        ({"iat": huge}, "claims"),
        ({"exp": huge}, "claims"),
        ({"iat": -huge}, "claims"),
        ({"iat": huge, "exp": huge + 60}, "claims"),
        ({"nbf": huge}, "claims"),
        ({"nbf": float("nan")}, "claims"),
        ({"iat": float("-inf")}, "claims"),
        # Finite each, and a life no number says.
        ({"iat": -1e308, "exp": 1e308}, "life"),
        ({"iat": 1e308, "exp": -1e308}, "life"),
        ({"iat": 1e308, "exp": 1e308}, "life"),
        ({"iat": -(10**300), "exp": 10**300}, "life"),
        ({"exp": 1e308}, "life"),
    ):
        token = signer.forged(header, {**base, **changed})
        with pytest.raises(TokenRefused) as error:
            verify(token, AttachedToken, keys=keys, audience=session)
        assert error.value.reason == reason, changed
        assert len(str(error.value)) < 200


def test_a_refusal_never_repeats_what_the_header_says(keys: PublishedKeys) -> None:
    # The header is anyone's to write: a refusal is a sentence that any
    # encoder writes and any log holds on one line.
    claims = {"iss": ISSUER}
    for header in (
        {"alg": "EdDSA", "typ": "mention+jwt", "kid": "\ud800"},
        {"alg": "EdDSA", "typ": "mention+jwt", "kid": "a\nb: c"},
        {"alg": "EdDSA", "typ": "mention+jwt", "kid": KEYS_NAME + "-v1\n"},
        {"alg": "\ud800", "typ": "mention+jwt", "kid": KEYS_NAME + "-v1"},
        {"alg": ["EdDSA"], "typ": "mention+jwt", "kid": KEYS_NAME + "-v1"},
        {"alg": 10**400, "typ": "mention+jwt", "kid": KEYS_NAME + "-v1"},
        {"alg": "EdDSA", "typ": "\ud800", "kid": KEYS_NAME + "-v1"},
        {"alg": "EdDSA", "typ": "mention+jwt", "kid": KEYS_NAME + "-v1", "crit": ["\ud800"]},
    ):
        token = f"{part(header)}.{part(claims)}.{b64(b'0' * 64)}"
        with pytest.raises(TokenRefused) as error:
            verify(token, MentionToken, keys=keys, audience=agent_audience(MENTIONED))
        message = str(error.value)
        assert message.encode("utf-8") and message.isprintable(), header
    assert keys.reads == 0


def nested(depth: int) -> str:
    return "[" * depth + "]" * depth


def test_a_header_or_claims_nested_past_any_parser_are_refused(
    signer: StandInSigner, keys: PublishedKeys
) -> None:
    # JSON nested deeper than the interpreter recurses, within a token's size.
    audience = agent_audience(MENTIONED)
    deep = nested(1400)
    claims = part(signer.claims(mention()))
    for header in (
        f'{{"alg":"EdDSA","typ":"mention+jwt","kid":"{signer.kid}","x":{deep}}}',
        f'{{"alg":{deep},"typ":"mention+jwt","kid":"{signer.kid}"}}',
        f'{{"alg":"EdDSA","typ":{deep},"kid":"{signer.kid}"}}',
        f'{{"alg":"EdDSA","typ":"mention+jwt","kid":{deep}}}',
        deep,
    ):
        signed = f"{b64(header.encode())}.{claims}"
        token = f"{signed}.{b64(signer._key.sign(signed.encode()))}"
        try:
            verify(token, MentionToken, keys=keys, audience=audience)
        except TokenRefused as error:
            assert error.reason in ("malformed", "algorithm", "type", "key"), header[:40]
    head = part({"alg": "EdDSA", "typ": "mention+jwt", "kid": signer.kid})
    said = json.dumps(signer.claims(mention()))
    for payload in (deep, said[:-1] + ',"x":' + deep + "}", said.replace('"ai-agents"', deep)):
        signed = f"{head}.{b64(payload.encode())}"
        token = f"{signed}.{b64(signer._key.sign(signed.encode()))}"
        try:
            verify(token, MentionToken, keys=keys, audience=audience)
        except TokenRefused as error:
            assert error.reason in ("malformed", "issuer"), payload[:40]


# ---------------------------------------------------------------------------
# The published keys
# ---------------------------------------------------------------------------


def test_an_unknown_version_costs_one_read_then_none(signer: StandInSigner, clock: Clock) -> None:
    keys = PublishedKeys(URL, fetch=signer.fetch, clock=clock)
    audience = agent_audience(MENTIONED)
    verify(signer.sign(mention()), MentionToken, keys=keys, audience=audience)
    assert signer.fetches == 1
    rotated = StandInSigner(version=2)
    token = rotated.sign(mention())
    # One read for the version not held, then refused with no read, however many ask.
    clock.now += 31
    for _ in range(100):
        assert refused(token, MentionToken, keys, audience) == "key"
    assert signer.fetches == 2
    # The version held still verifies meanwhile, with no read.
    verify(signer.sign(mention()), MentionToken, keys=keys, audience=audience)
    assert signer.fetches == 2
    # Thirty seconds on, one more read, and no more.
    clock.now += 30
    for _ in range(100):
        assert refused(token, MentionToken, keys, audience) == "key"
    assert signer.fetches == 3


def test_a_rotation_is_picked_up_at_the_next_read(clock: Clock) -> None:
    old, new = StandInSigner(1), StandInSigner(2)
    published = [old.jwk()]
    reads: list[str] = []

    def fetch(url: str) -> dict:
        reads.append(url)
        return {"keys": list(published)}

    keys = PublishedKeys(URL, fetch=fetch, clock=clock)
    audience = agent_audience(MENTIONED)
    verify(old.sign(mention()), MentionToken, keys=keys, audience=audience)
    published.insert(0, new.jwk())
    clock.now += 30
    verify(new.sign(mention()), MentionToken, keys=keys, audience=audience)
    verify(old.sign(mention()), MentionToken, keys=keys, audience=audience)
    assert reads == [URL, URL]
    # The old version dropped: refused once the keys held are read again.
    published.pop()
    clock.now += 301
    verify(new.sign(mention()), MentionToken, keys=keys, audience=audience)
    assert refused(old.sign(mention()), MentionToken, keys, audience) == "key"
    assert len(reads) == 3


def test_a_failed_read_keeps_the_keys_held(signer: StandInSigner, clock: Clock) -> None:
    keys = PublishedKeys(URL, fetch=signer.fetch, clock=clock)
    audience = agent_audience(MENTIONED)
    token = signer.sign(mention())
    verify(token, MentionToken, keys=keys, audience=audience)
    signer.down = True
    clock.now += 301
    for _ in range(50):
        verify(token, MentionToken, keys=keys, audience=audience)
    assert signer.fetches == 2
    clock.now += 30
    verify(token, MentionToken, keys=keys, audience=audience)
    assert signer.fetches == 3


def test_with_no_key_at_all_every_token_is_refused(signer: StandInSigner, clock: Clock) -> None:
    signer.down = True
    keys = PublishedKeys(URL, fetch=signer.fetch, clock=clock)
    for _ in range(20):
        assert (
            refused(signer.sign(mention()), MentionToken, keys, agent_audience(MENTIONED)) == "key"
        )
    assert signer.fetches == 1
    with pytest.raises(ValueError, match="not set"):
        PublishedKeys("")


def test_a_document_with_a_private_member_is_refused_whole(
    signer: StandInSigner, clock: Clock
) -> None:
    documents: list[Any] = [
        {"keys": [{**signer.jwk(), "d": "c2VjcmV0"}]},
        # Even on a key that is not the ring's.
        {
            "keys": [
                signer.jwk(),
                {"kty": "OKP", "crv": "Ed25519", "kid": "other-v1", "x": "AA", "d": "c2VjcmV0"},
            ]
        },
        {"keys": [signer.jwk()] * 17},
        {"keys": [{**signer.jwk(), "x": "AAAA"}]},
        {"keys": "none"},
        [],
    ]
    for document in documents:
        keys = PublishedKeys(URL, fetch=lambda url, document=document: document, clock=clock)
        assert (
            refused(signer.sign(mention()), MentionToken, keys, agent_audience(MENTIONED)) == "key"
        )
    # A key of another kind or another ring is passed over, the ring's is read.
    mixed = {
        "keys": [
            {"kty": "RSA", "kid": signer.kid, "n": "AQAB", "e": "AQAB"},
            {**StandInSigner().jwk(), "kid": "ai-agents-host-v1"},
            {**StandInSigner().jwk(), "alg": "ES256"},
            signer.jwk(),
        ]
    }
    keys = PublishedKeys(URL, fetch=lambda url: mixed, clock=clock)
    verify(signer.sign(mention()), MentionToken, keys=keys, audience=agent_audience(MENTIONED))


def test_a_missing_signature_library_is_said_not_read_as_an_unpublished_key(
    signer: StandInSigner, clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    from agent_teams.mentions import verifier

    keys = PublishedKeys(URL, fetch=signer.fetch, clock=clock)
    token = signer.sign(mention())
    monkeypatch.setattr(verifier, "_ed25519", None)
    monkeypatch.setitem(sys.modules, "cryptography.exceptions", None)
    # Said each time, with what to install; no read is spent and none is held back.
    for _ in range(3):
        with pytest.raises(ImportError, match=r"pip install 'agent-teams\[mentions\]'"):
            verify(token, MentionToken, keys=keys, audience=agent_audience(MENTIONED))
    assert asyncio.run(_missing(token, keys)) == "ImportError"
    assert signer.fetches == 0 and keys.reads == 0
    monkeypatch.undo()
    verify(token, MentionToken, keys=keys, audience=agent_audience(MENTIONED))
    assert signer.fetches == 1


async def _missing(token: str, keys: PublishedKeys) -> str:
    try:
        await verify_async(token, MentionToken, keys=keys, audience=agent_audience(MENTIONED))
    except ImportError as error:
        return type(error).__name__
    return "read"


# ---------------------------------------------------------------------------
# The read of the keys, over HTTP
# ---------------------------------------------------------------------------


class Published(http.server.BaseHTTPRequestHandler):
    """A stand-in for where the keys are published, and for what else may answer there."""

    protocol_version = "HTTP/1.1"

    def log_message(self, *_: Any) -> None:
        pass

    def do_GET(self) -> None:  # http.server's name
        site = self.server.site  # type: ignore[attr-defined]
        site.asked.append((self.path, dict(self.headers)))
        answer = getattr(self, "answer_" + self.path.strip("/").replace("-", "_"))
        try:
            answer(site)
        except (BrokenPipeError, ConnectionResetError):
            pass
        self.close_connection = True

    def _send(self, body: bytes, status: int = 200, **headers: str) -> None:
        self.send_response(status)
        for name, value in {"Content-Length": str(len(body)), **headers}.items():
            self.send_header(name.replace("_", "-"), value)
        self.end_headers()
        self.wfile.write(body)

    def answer_keys(self, site: Any) -> None:
        self._send(json.dumps(site.document).encode(), Content_Type="application/json")

    def answer_long(self, site: Any) -> None:
        # More than a document of the ring, and the size said up front.
        self._send(b" " * 70000 + json.dumps(site.document).encode())

    def answer_endless(self, site: Any) -> None:
        # No size said: 200 KiB at once, then the rest held back for as long as it is read.
        self.send_response(200)
        self.send_header("Transfer-Encoding", "chunked")
        self.end_headers()
        chunk = b" " * 4096
        for _ in range(50):
            self.wfile.write(b"1000\r\n" + chunk + b"\r\n")
        self.wfile.flush()
        site.release.wait(20)

    def answer_packed(self, site: Any) -> None:
        # 16 MiB of spaces in 16 KiB on the wire.
        body = gzip.compress(b" " * (16 << 20) + json.dumps(site.document).encode())
        self._send(body, Content_Encoding="gzip")

    def answer_slow(self, site: Any) -> None:
        self.send_response(200)
        self.send_header("Transfer-Encoding", "chunked")
        self.end_headers()
        for _ in range(100):
            self.wfile.write(b"1\r\n \r\n")
            self.wfile.flush()
            if site.release.wait(0.05):
                return

    def answer_drip_headers(self, site: Any) -> None:
        # The answer's head, a few bytes at a time: never one wait too long.
        head = b"HTTP/1.1 200 OK\r\n" + b"".join(
            b"X-Pad-%d: %s\r\n" % (n, b"x" * 20) for n in range(60)
        )
        for at in range(0, len(head), 16):
            self.wfile.write(head[at : at + 16])
            self.wfile.flush()
            if site.release.wait(0.05):
                return

    def answer_drip_body(self, site: Any) -> None:
        # A body whose every chunk comes just before a wait would be too long.
        self.send_response(200)
        self.send_header("Transfer-Encoding", "chunked")
        self.end_headers()
        self.wfile.flush()
        for _ in range(20):
            if site.release.wait(0.4):
                return
            self.wfile.write(b"1\r\n \r\n")
            self.wfile.flush()

    def answer_moved(self, site: Any) -> None:
        self._send(b"", 302, Location=site.elsewhere + "/keys")

    def answer_moved_here(self, site: Any) -> None:
        self._send(b"", 307, Location="/keys")

    def answer_not_json(self, site: Any) -> None:
        self._send(b"<html>" + b"[" * 3000)

    def answer_gone(self, site: Any) -> None:
        self._send(b"{}", 503)


class Site:
    def __init__(self, document: Any) -> None:
        self.document = document
        self.asked: list[tuple[str, dict[str, str]]] = []
        self.release = threading.Event()
        self.elsewhere = ""
        self._server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Published)
        self._server.daemon_threads = True
        self._server.site = self  # type: ignore[attr-defined]
        self.url = f"http://127.0.0.1:{self._server.server_address[1]}"
        self._thread = threading.Thread(
            target=self._server.serve_forever, args=(0.01,), daemon=True
        )
        self._thread.start()

    def close(self) -> None:
        self.release.set()
        self._server.shutdown()
        self._server.server_close()
        self._thread.join(5)


@pytest.fixture
def site(signer: StandInSigner) -> Any:
    opened = Site({"keys": [signer.jwk()]})
    yield opened
    opened.close()


def test_the_keys_are_read_over_http(signer: StandInSigner, site: Site) -> None:
    keys = PublishedKeys(site.url + "/keys")
    token = signer.sign(mention())
    for _ in range(50):
        verify(token, MentionToken, keys=keys, audience=agent_audience(MENTIONED))
    assert [path for path, _ in site.asked] == ["/keys"] and keys.reads == 1
    # Asked as it is, not packed: what is read is what is counted.
    said = {name.lower(): value for name, value in site.asked[0][1].items()}
    assert said["accept-encoding"] == "identity" and said["user-agent"] == "agent-teams"


@pytest.mark.parametrize("path", ["/long", "/endless", "/packed"])
def test_a_document_longer_than_the_rings_is_not_read_to_its_end(
    signer: StandInSigner, site: Site, path: str
) -> None:
    started = time.monotonic()
    with pytest.raises(ValueError, match="not a JWKS document of this ring"):
        PublishedKeys._get(site.url + path)
    # Refused at the limit: not after the body, and not when the server gives up.
    assert time.monotonic() - started < 3
    keys = PublishedKeys(site.url + path)
    assert refused(signer.sign(mention()), MentionToken, keys, agent_audience(MENTIONED)) == "key"


async def test_a_long_document_is_refused_from_a_coroutine_too(
    signer: StandInSigner, site: Site
) -> None:
    keys = PublishedKeys(site.url + "/endless")
    started = time.monotonic()
    for _ in range(3):
        with pytest.raises(TokenRefused) as error:
            await verify_async(
                signer.sign(mention()), MentionToken, keys=keys, audience=agent_audience(MENTIONED)
            )
        assert error.value.reason == "key"
    # One read at most every 30 s, the refused one included.
    assert time.monotonic() - started < 3 and keys.reads == 1 and len(site.asked) == 1


def test_a_read_has_one_deadline_however_slowly_it_is_answered(
    site: Site, monkeypatch: pytest.MonkeyPatch
) -> None:
    from agent_teams.mentions import verifier

    monkeypatch.setattr(verifier, "_READ_TIMEOUT_S", 0.5)
    started = time.monotonic()
    with pytest.raises(TimeoutError):
        PublishedKeys._get(site.url + "/slow")
    assert time.monotonic() - started < 3


@pytest.mark.parametrize("path", ["/drip-headers", "/drip-body", "/slow"])
def test_the_deadline_is_one_over_the_head_the_body_and_the_end(
    site: Site, monkeypatch: pytest.MonkeyPatch, path: str
) -> None:
    from agent_teams.mentions import verifier

    monkeypatch.setattr(verifier, "_READ_TIMEOUT_S", 0.5)
    started = time.monotonic()
    with pytest.raises(TimeoutError):
        PublishedKeys._get(site.url + path)
    # The bound said, and the time to let go of the connection: never a
    # second wait as long as the first.
    assert 0.45 < time.monotonic() - started < 0.75


async def test_the_deadline_holds_from_a_coroutine_too(
    site: Site, monkeypatch: pytest.MonkeyPatch
) -> None:
    from agent_teams.mentions import verifier

    monkeypatch.setattr(verifier, "_READ_TIMEOUT_S", 0.5)
    started = time.monotonic()
    with pytest.raises(TimeoutError):
        PublishedKeys._get(site.url + "/drip-headers")
    assert time.monotonic() - started < 0.75


def test_a_redirect_is_not_followed(signer: StandInSigner, site: Site) -> None:
    elsewhere = Site({"keys": [signer.jwk()]})
    try:
        site.elsewhere = elsewhere.url
        for path in ("/moved", "/moved-here"):
            with pytest.raises(Exception, match=r"30[27]|[Rr]edirect"):
                PublishedKeys._get(site.url + path)
            keys = PublishedKeys(site.url + path)
            assert (
                refused(signer.sign(mention()), MentionToken, keys, agent_audience(MENTIONED))
                == "key"
            )
        # Neither to another host nor to its own.
        assert elsewhere.asked == [] and "/keys" not in [path for path, _ in site.asked]
    finally:
        elsewhere.close()


@pytest.mark.parametrize("path", ["/not-json", "/gone"])
def test_what_is_not_the_document_keeps_the_keys_held(
    signer: StandInSigner, site: Site, clock: Clock, path: str
) -> None:
    held = {"url": site.url + "/keys"}
    keys = PublishedKeys(site.url, fetch=lambda url: PublishedKeys._get(held["url"]), clock=clock)
    token = signer.sign(mention())
    verify(token, MentionToken, keys=keys, audience=agent_audience(MENTIONED))
    held["url"] = site.url + path
    clock.now += 301
    verify(token, MentionToken, keys=keys, audience=agent_audience(MENTIONED))
    assert keys.reads == 2 and [asked for asked, _ in site.asked] == ["/keys", path]


# ---------------------------------------------------------------------------
# From a coroutine
# ---------------------------------------------------------------------------


async def test_the_loop_never_waits_on_a_key_read(signer: StandInSigner) -> None:
    threads: list[int] = []
    release = threading.Event()

    def fetch(url: str) -> dict:
        threads.append(threading.get_ident())
        release.wait(5)
        return signer.fetch(url)

    keys = PublishedKeys(URL, fetch=fetch)
    audience = agent_audience(MENTIONED)
    token = signer.sign(mention())
    first = [
        asyncio.ensure_future(verify_async(token, MentionToken, keys=keys, audience=audience))
        for _ in range(20)
    ]
    # The read is under way in a thread, and the loop still turns.
    for _ in range(50):
        await asyncio.sleep(0.001)
        if threads:
            break
    assert threads and threads[0] != threading.get_ident()
    assert not any(task.done() for task in first)
    release.set()
    assert all(read.agent_uid == MENTIONED for read in await asyncio.gather(*first))
    # Twenty tokens asked at once, then a thousand more: one read.
    for _ in range(1000):
        await verify_async(token, MentionToken, keys=keys, audience=audience)
    assert signer.fetches == 1
    with pytest.raises(TokenRefused):
        await verify_async(token, AttachedToken, keys=keys, audience=audience)


def test_what_a_verification_costs(signer: StandInSigner, keys: PublishedKeys) -> None:
    """Tens of microseconds on any machine: far under a millisecond."""
    token = signer.sign(attached())
    audience = session_audience(SESSION)
    verify(token, AttachedToken, keys=keys, audience=audience)
    rounds = 2000
    started = time.perf_counter()
    for _ in range(rounds):
        verify(token, AttachedToken, keys=keys, audience=audience)
    each = (time.perf_counter() - started) / rounds
    assert each < 0.001, f"{each * 1e6:.0f} µs per token"


def test_the_signature_library_is_imported_at_the_first_verification() -> None:
    probe = (
        "import sys, json; import agent_teams, agent_teams.mentions; "
        "import agent_teams.mentions.verifier, agent_teams.mentions.proofs; "
        "print(json.dumps([name for name in ('cryptography', 'jwt', 'httpx', 'pydantic', 'asyncio', "
        "'agent_teams.mentions.contract') if name in sys.modules]))"
    )
    result = subprocess.run(  # noqa: S603 - our own interpreter and probe
        [sys.executable, "-c", probe], capture_output=True, text=True, check=True
    )
    assert json.loads(result.stdout.strip().splitlines()[-1]) == []


def test_nothing_refused_says_the_token(signer: StandInSigner, keys: PublishedKeys) -> None:
    other = StandInSigner().sign(mention())
    with pytest.raises(TokenRefused) as error:
        verify(other, MentionToken, keys=keys, audience=agent_audience(MENTIONED))
    signature = other.rsplit(".", 1)[1]
    assert signature not in str(error.value) and other.split(".")[1] not in str(error.value)
    assert Ed25519PrivateKey  # the stand-in's only: this package signs no session token
