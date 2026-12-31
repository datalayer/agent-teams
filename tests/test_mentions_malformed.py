# Copyright (c) 2025-2026 Datalayer, Inc.
#
# BSD 3-Clause License

"""Whatever a token or a proof says, a verifier answers it or refuses it: nothing else comes out.

Every claim and every header member of every token and proof, replaced in
turn by each value JSON can say in its place (nothing, a boolean, a number
no clock can say, a list, an object, half a character), signed by the key a
verifier trusts, and read. What is accepted says exactly what was presented;
what is refused is refused in a sentence any log can hold.
"""

# ruff: noqa: B023 - every lambda here is called at once, in the loop that makes it

from __future__ import annotations

import copy
import dataclasses
import itertools
import json
import time
from collections.abc import Iterator
from typing import Any, Callable

import pytest

from agent_teams.mentions.proofs import (
    HELLO_PROOF_TYP,
    HTTP_PROOF_TYP,
    MachineKey,
    Proof,
    thumbprint,
    token_hash,
    verify_hello_proof,
    verify_http_proof,
)
from agent_teams.mentions.tokens import (
    AttachedToken,
    MentionToken,
    RevocationNotice,
    TokenRefused,
)
from agent_teams.mentions.verifier import PublishedKeys, verify, verify_async

from .session_keys import ATTACHED, SESSION, StandInSigner, b64, part
from .test_mentions_tokens import JKT, TURN, attached, mention

NOW = 1_800_000_000
URL = "https://runtime.test/api/v1/agents/01JAAAAAAAAAAAAAAAAAAAAAAA/messages"
NONCE = "bm9uY2U"
MISSING = object()

HUGE = 10**400
NUMBERS: list[Any] = [
    0,
    1,
    -1,
    NOW,
    NOW + 60,
    2**63,
    HUGE,
    -HUGE,
    0.5,
    1e308,
    -1e308,
    float("inf"),
    float("-inf"),
    float("nan"),
]
VALUES: list[Any] = [
    MISSING,
    None,
    True,
    False,
    *NUMBERS,
    [],
    [None],
    ["a"],
    [[]],
    {},
    {"a": 1},
    "",
    " ",
    "a",
    "é",
    "\ud800",
    "a\udfffb",
    "\x00",
    "a\nb",
    "x" * 300,
]

SHAPES: list[Any] = [
    mention(),
    attached(),
    RevocationNotice(session=SESSION, reason="session_ended"),
    RevocationNotice(
        session=SESSION, reason="agent_removed", invite="invite-1", agent_uid=ATTACHED, jkt=JKT
    ),
]
SHAPE_IDS = ["mention", "attached", "notice-whole-session", "notice-named"]


def paths(said: Any, under: tuple[str, ...] = ()) -> Iterator[tuple[str, ...]]:
    for name, value in said.items():
        yield (*under, name)
        if isinstance(value, dict):
            yield from paths(value, (*under, name))


def changed(said: dict[str, Any], path: tuple[str, ...], value: Any) -> dict[str, Any]:
    said = copy.deepcopy(said)
    member = said
    for name in path[:-1]:
        member = member[name]
    if value is MISSING:
        member.pop(path[-1], None)
    else:
        member[path[-1]] = value
    return said


def same(one: Any, other: Any) -> bool:
    """Equal as JSON says it: ``True`` is not ``1``, ``1`` is not ``1.0``."""
    return json.dumps(one, sort_keys=True) == json.dumps(other, sort_keys=True)


def read(call: Callable[[], Any], what: str) -> Any:
    """What `call` answers, ``None`` when it refuses; anything else fails."""
    try:
        return call()
    except TokenRefused as refusal:
        sentence = str(refusal)
        assert isinstance(refusal.reason, str) and refusal.reason.isidentifier(), what
        assert sentence.encode("utf-8") and sentence.isprintable() and len(sentence) < 300, what
        return None
    except Exception as error:  # the point: nothing else may come out
        pytest.fail(f"{what}: {type(error).__name__} came out, not a refusal")


def says_what_was_presented(token: Any, presented: dict[str, Any], what: str) -> None:
    for name, value in token.claims().items():
        assert same(value, presented.get(name)), f"{what}: `{name}` read as another value"
    if isinstance(token, RevocationNotice):
        for name in ("invite", "agent", "jkt"):
            if name not in token.claims():
                assert presented.get(name, "") == "", f"{what}: `{name}` read as nothing"
        assert token.whole_session == (not token.claims().keys() & {"invite", "agent", "jkt"})
    assert token.audience == presented["aud"], what
    json.dumps(dataclasses.asdict(token), ensure_ascii=False).encode("utf-8")


@pytest.fixture(scope="module")
def signer() -> StandInSigner:
    return StandInSigner()


@pytest.fixture(scope="module")
def keys(signer: StandInSigner) -> PublishedKeys:
    return PublishedKeys("https://ai-agents.test/keys", fetch=signer.fetch)


def cases(signer: StandInSigner, shape: Any) -> Iterator[tuple[str, dict[str, Any], str]]:
    """Every (what, claims presented, token) of one shape."""
    header = {"alg": "EdDSA", "kid": signer.kid, "typ": shape.TYP}
    base = signer.claims(shape, now=NOW)
    names = [*paths(base), ("nbf",), ("zzz",), ("invite",), ("agent",), ("jkt",)]
    for path in dict.fromkeys(names):
        if len(path) > 1 and not isinstance(base.get(path[0]), dict):
            continue
        for value in VALUES:
            claims = changed(base, path, value)
            what = f"{type(shape).__name__} {'.'.join(path)}={value!r:.40}"
            yield what, claims, signer.forged(header, claims)


@pytest.mark.parametrize("shape", SHAPES, ids=SHAPE_IDS)
def test_any_value_in_any_claim_is_read_or_refused(
    signer: StandInSigner, keys: PublishedKeys, shape: Any
) -> None:
    kind, read_ones = type(shape), 0
    for what, claims, token in cases(signer, shape):
        verified = read(
            lambda: verify(token, kind, keys=keys, audience=shape.audience, now=NOW), what
        )
        if verified is not None:
            read_ones += 1
            says_what_was_presented(verified, claims, what)
        # The shape alone, handed claims no verifier checked.
        direct = read(lambda: kind.from_claims(claims), what)
        if direct is not None:
            json.dumps(dataclasses.asdict(direct), ensure_ascii=False).encode("utf-8")
    # The untouched claims are among the cases, and are read.
    assert read_ones >= 1
    assert keys.reads == 1


async def test_any_value_in_any_claim_is_read_or_refused_from_a_coroutine(
    signer: StandInSigner, keys: PublishedKeys
) -> None:
    shape = SHAPES[2]
    for what, claims, token in cases(signer, shape):
        try:
            verified = await verify_async(
                token, RevocationNotice, keys=keys, audience=shape.audience, now=NOW
            )
        except TokenRefused:
            continue
        says_what_was_presented(verified, claims, what)


def test_a_notice_cuts_a_whole_session_only_when_it_names_nothing(
    signer: StandInSigner, keys: PublishedKeys
) -> None:
    # The one outcome that matters most, said on its own: of every value in
    # every selector, only the empty string (or no claim) reads as "everyone".
    ended = RevocationNotice(session=SESSION, reason="session_ended")
    header = {"alg": "EdDSA", "kid": signer.kid, "typ": ended.TYP}
    base = signer.claims(ended, now=NOW)
    other = attached(invite="other", jkt="B" * 43)
    for names in (("invite",), ("agent",), ("jkt",), ("invite", "agent", "jkt")):
        for value in VALUES:
            claims = base
            for name in names:
                claims = changed(claims, (name,), value)
            token = signer.forged(header, claims)
            what = f"{names}={value!r:.40}"
            notice = read(
                lambda: verify(
                    token, RevocationNotice, keys=keys, audience=ended.audience, now=NOW
                ),
                what,
            )
            if value is MISSING or (isinstance(value, str) and value == ""):
                assert notice is not None and notice.whole_session, what
            else:
                assert notice is None or not notice.whole_session, what
                assert notice is None or not notice.cuts(other), what


def test_any_times_are_read_or_refused(signer: StandInSigner, keys: PublishedKeys) -> None:
    shape = attached()
    header = {"alg": "EdDSA", "kid": signer.kid, "typ": shape.TYP}
    base = signer.claims(shape, now=NOW)
    for iat, exp, nbf in itertools.product(NUMBERS, NUMBERS, [MISSING, *NUMBERS]):
        claims = {**base, "iat": iat, "exp": exp, **({} if nbf is MISSING else {"nbf": nbf})}
        what = f"iat={iat!r:.20} exp={exp!r:.20} nbf={nbf!r:.20}"
        token = signer.forged(header, claims)
        verified = read(
            lambda: verify(token, AttachedToken, keys=keys, audience=shape.audience, now=NOW), what
        )
        if verified is not None:
            assert 1 <= exp - iat <= 300 and iat <= NOW + 30 and exp > NOW - 30, what


def test_any_value_in_the_header_or_as_the_claims_is_refused(
    signer: StandInSigner, keys: PublishedKeys
) -> None:
    shape = mention()
    header = {"alg": "EdDSA", "kid": signer.kid, "typ": shape.TYP}
    claims = signer.claims(shape, now=NOW)
    names = ("alg", "kid", "typ", "crit", "b64", "jwk", "jku", "x5c", "x5u", "x5t", "zzz")
    for name, value in itertools.product(names, VALUES):
        said = changed(header, (name,), value)
        what = f"header {name}={value!r:.40}"
        token = signer.forged(said, claims)
        verified = read(
            lambda: verify(token, MentionToken, keys=keys, audience=shape.audience, now=NOW), what
        )
        assert verified is None or name == "zzz" or same(said, header), what
    for value in VALUES[1:]:
        token = signer.forged(header, value)
        what = f"claims={value!r:.40}"
        verified = read(
            lambda: verify(token, MentionToken, keys=keys, audience=shape.audience, now=NOW), what
        )
        assert verified is None, what
    assert keys.reads == 1


def test_a_text_is_the_tokens_or_is_not() -> None:
    token = mention()
    assert token.signs(**TURN)
    for value in VALUES:
        assert token.signs(**{**TURN, "text": value}) is False


# ---------------------------------------------------------------------------
# Proofs: signed by the peer's own key, so every member is the peer's to write
# ---------------------------------------------------------------------------


@pytest.fixture(scope="module")
def key() -> MachineKey:
    return MachineKey.generate()


@pytest.fixture(scope="module")
def token(key: MachineKey, signer: StandInSigner) -> str:
    return signer.sign(attached(jkt=key.jkt))


def proof_of(key: MachineKey, header: Any, claims: Any) -> str:
    signed = f"{part(header)}.{part(claims)}"
    return f"{signed}.{b64(key._key.sign(signed.encode()))}"


def proofs(key: MachineKey, token: str) -> list[tuple[str, dict[str, Any], Callable[[str], Proof]]]:
    said = {"iat": NOW, "jti": "proof-1", "ath": token_hash(token)}
    return [
        (
            HTTP_PROOF_TYP,
            {"htm": "POST", "htu": URL, **said},
            lambda proof: verify_http_proof(
                proof, method="POST", url=URL, token=token, jkt=key.jkt, now=NOW
            ),
        ),
        (
            HELLO_PROOF_TYP,
            {"nonce": NONCE, **said},
            lambda proof: verify_hello_proof(proof, nonce=NONCE, token=token, jkt=key.jkt, now=NOW),
        ),
    ]


def test_any_value_in_any_claim_of_a_proof_is_read_or_refused(key: MachineKey, token: str) -> None:
    for typ, base, check in proofs(key, token):
        header = {"typ": typ, "alg": "EdDSA", "jwk": key.jwk}
        assert check(proof_of(key, header, base)).jti == "proof-1"
        for name in dict.fromkeys((*base, "htm", "htu", "nonce", "zzz")):
            for value in VALUES:
                claims = changed(base, (name,), value)
                what = f"{typ} {name}={value!r:.40}"
                proof = proof_of(key, header, claims)
                verified = read(lambda: check(proof), what)
                if verified is None:
                    continue
                # Read: then it said what the call is, and its id is text.
                for must in base:
                    if must not in ("iat", "jti"):
                        assert same(claims.get(must), base[must]), what
                assert abs(claims["iat"] - NOW) <= 60, what
                assert verified.jti == claims["jti"] and verified.jkt == key.jkt, what
                verified.replay_key.encode("utf-8")
        for value in VALUES[1:]:
            what = f"{typ} claims={value!r:.40}"
            assert read(lambda: check(proof_of(key, header, value)), what) is None, what


def test_any_value_in_the_header_of_a_proof_is_read_or_refused(key: MachineKey, token: str) -> None:
    names: list[tuple[str, ...]] = [
        ("typ",),
        ("alg",),
        ("jwk",),
        ("jwk", "kty"),
        ("jwk", "crv"),
        ("jwk", "x"),
        ("jwk", "d"),
        ("jwk", "zzz"),
        ("kid",),
        ("crit",),
        ("b64",),
        ("jku",),
        ("x5c",),
        ("zzz",),
    ]
    for typ, base, check in proofs(key, token):
        header = {"typ": typ, "alg": "EdDSA", "jwk": key.jwk}
        for path, value in itertools.product(names, VALUES):
            said = changed(header, path, value)
            what = f"{typ} header {'.'.join(path)}={value!r:.40}"
            verified = read(lambda: check(proof_of(key, said, base)), what)
            harmless = path in (("zzz",), ("kid",), ("jwk", "zzz"))
            assert verified is None or harmless or same(said, header), what
    for value in VALUES:
        read(lambda: thumbprint(value), f"thumbprint({value!r:.40})")


def test_json_nested_past_the_parser_is_refused_in_a_proof(key: MachineKey, token: str) -> None:
    deep = "[" * 1400 + "]" * 1400
    for typ, base, check in proofs(key, token):
        head = json.dumps({"typ": typ, "alg": "EdDSA", "jwk": key.jwk})
        said = json.dumps(base)
        for header, payload in (
            (head[:-1] + ',"x":' + deep + "}", said),
            (head.replace('"EdDSA"', deep), said),
            (deep, said),
            (head, said[:-1] + ',"x":' + deep + "}"),
            (head, said.replace('"proof-1"', deep)),
            (head, deep),
        ):
            signed = f"{b64(header.encode())}.{b64(payload.encode())}"
            proof = f"{signed}.{b64(key._key.sign(signed.encode()))}"
            read(lambda: check(proof), f"{typ} nested")


def test_a_refusal_costs_no_more_than_a_verification(
    signer: StandInSigner, keys: PublishedKeys
) -> None:
    shape = attached()
    header = {"alg": "EdDSA", "kid": signer.kid, "typ": shape.TYP}
    tokens = [
        signer.forged(header, changed(signer.claims(shape, now=NOW), ("iat",), value))
        for value in VALUES[1:]
    ]
    started = time.perf_counter()
    for _ in range(20):
        for token in tokens:
            read(
                lambda: verify(token, AttachedToken, keys=keys, audience=shape.audience, now=NOW),
                "",
            )
    each = (time.perf_counter() - started) / (20 * len(tokens))
    assert each < 0.001, f"{each * 1e6:.0f} µs per refusal"
