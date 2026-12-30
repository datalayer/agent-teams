# Copyright (c) 2025-2026 Datalayer, Inc.
#
# BSD 3-Clause License

"""An attached agent's safeguards: what it posts per mention and per hour,
and whether it is present, read from its open waits alone.

The clock is given to every call: nothing sleeps.
"""

from __future__ import annotations

import pytest

from agent_teams.mentions.contract import (
    ATTACHED_POSTS_PER_HOUR,
    ATTACHED_POSTS_PER_MINUTE,
    ATTACHED_PRESENT_S,
    ATTACHED_PROGRESS_POSTS,
)
from agent_teams.mentions.safeguards import (
    MENTION_ANSWERED,
    NO_MENTION,
    NOT_ATTACHED,
    OTHER_MENTION,
    PROGRESS_SPENT,
    TOO_MANY_A_MINUTE,
    TOO_MANY_AN_HOUR,
    PostRefused,
    Safeguard,
    not_attached,
)


def test_the_limits_are_the_decided_ones() -> None:
    assert (ATTACHED_PROGRESS_POSTS, ATTACHED_POSTS_PER_HOUR, ATTACHED_PRESENT_S) == (3, 60, 60)


# --- posts ---------------------------------------------------------------------------------


def test_the_fourth_progress_post_is_refused_and_the_answer_still_goes() -> None:
    guard = Safeguard()
    guard.mention_opened("m1")
    for n in range(ATTACHED_PROGRESS_POSTS):
        guard.admit(float(n))
    with pytest.raises(PostRefused) as refused:
        guard.admit(3.0)
    assert refused.value.status == 429
    assert refused.value.sentence == PROGRESS_SPENT.format(most=ATTACHED_PROGRESS_POSTS)
    # The answer is not a progress post: it is admitted.
    guard.admit(4.0, "m1")


def test_a_post_after_the_answer_is_refused() -> None:
    guard = Safeguard()
    guard.mention_opened("m1")
    guard.admit(0.0, "m1")
    guard.mention_closed(0.0, answered=True)
    for reply in ("", "m1"):
        with pytest.raises(PostRefused) as refused:
            guard.admit(1.0, reply)
        assert (refused.value.status, refused.value.sentence) == (429, MENTION_ANSWERED)
    assert MENTION_ANSWERED == "This mention is answered: wait for the next one."


def test_a_post_with_no_open_mention_is_refused() -> None:
    guard = Safeguard()
    with pytest.raises(PostRefused) as refused:
        guard.admit(0.0)
    assert (refused.value.status, refused.value.sentence) == (429, NO_MENTION)
    # A mention that ended without its answer (its deadline) is open no more.
    guard.mention_opened("m1")
    guard.mention_closed(0.0, answered=False)
    with pytest.raises(PostRefused) as late:
        guard.admit(1.0, "m1")
    assert late.value.sentence == NO_MENTION


def test_an_answer_to_another_mention_than_the_open_one_is_refused() -> None:
    guard = Safeguard()
    guard.mention_opened("m2")
    with pytest.raises(PostRefused) as refused:
        guard.admit(0.0, "m1")
    assert (refused.value.status, refused.value.sentence) == (429, OTHER_MENTION)


def test_a_new_mention_opens_the_count_again() -> None:
    guard = Safeguard()
    guard.mention_opened("m1")
    for n in range(ATTACHED_PROGRESS_POSTS):
        guard.admit(float(n))
    guard.admit(3.0, "m1")
    guard.mention_closed(3.0, answered=True)
    guard.mention_opened("m2")
    for n in range(ATTACHED_PROGRESS_POSTS):
        guard.admit(100.0 + n)
    guard.admit(200.0, "m2")


def test_the_hourly_limit_holds_across_mentions() -> None:
    guard = Safeguard()
    now, posted = 0.0, 0
    while posted < ATTACHED_POSTS_PER_HOUR:
        # A mention every 30 s, answered at once: never over the minute's limit.
        guard.mention_opened(f"m{posted}")
        guard.admit(now, f"m{posted}")
        guard.mention_closed(now, answered=True)
        now += 30.0
        posted += 1
    assert now < 3600.0
    guard.mention_opened("over")
    with pytest.raises(PostRefused) as refused:
        guard.admit(now, "over")
    assert refused.value.status == 429
    assert refused.value.sentence == TOO_MANY_AN_HOUR.format(most=ATTACHED_POSTS_PER_HOUR)
    # An hour after its first post, one more goes.
    guard.admit(3600.0, "over")


def test_the_minutes_limit_holds_across_mentions() -> None:
    guard = Safeguard()
    for n in range(ATTACHED_POSTS_PER_MINUTE):
        guard.mention_opened(f"m{n}")
        guard.admit(float(n), f"m{n}")
        guard.mention_closed(float(n), answered=True)
    guard.mention_opened("over")
    with pytest.raises(PostRefused) as refused:
        guard.admit(10.0, "over")
    assert refused.value.sentence == TOO_MANY_A_MINUTE.format(most=ATTACHED_POSTS_PER_MINUTE)
    guard.admit(60.0, "over")


def test_a_refused_post_counts_for_nothing() -> None:
    guard = Safeguard()
    guard.mention_opened("m1")
    for n in range(ATTACHED_PROGRESS_POSTS):
        guard.admit(float(n))
    for n in range(100):
        with pytest.raises(PostRefused):
            guard.admit(3.0 + n / 100)
    assert len(guard.posts) == ATTACHED_PROGRESS_POSTS
    guard.admit(5.0, "m1")


def test_a_check_says_what_admit_would_and_counts_nothing() -> None:
    guard = Safeguard()
    with pytest.raises(PostRefused) as refused:
        guard.check(0.0)
    assert refused.value.sentence == NO_MENTION
    guard.mention_opened("m1")
    for _ in range(100):
        guard.check(1.0)
        guard.check(1.0, "m1")
    assert (guard.progress, len(guard.posts)) == (0, 0)
    for n in range(ATTACHED_PROGRESS_POSTS):
        guard.admit(float(n))
    with pytest.raises(PostRefused):
        guard.check(3.0)
    guard.check(3.0, "m1")
    # The answer closes the mention where it is kept: a post that was
    # checked before it, and waited behind it, is refused when admitted.
    guard.admit(3.0, "m1")
    guard.mention_closed(3.0, answered=True)
    with pytest.raises(PostRefused) as late:
        guard.admit(3.5)
    assert late.value.sentence == MENTION_ANSWERED
    assert len(guard.posts) == ATTACHED_PROGRESS_POSTS + 1


def test_another_agents_count_is_untouched() -> None:
    one, other = Safeguard(), Safeguard()
    one.mention_opened("m1")
    other.mention_opened("m1")
    for n in range(ATTACHED_PROGRESS_POSTS):
        one.admit(float(n))
    with pytest.raises(PostRefused):
        one.admit(3.0)
    for n in range(ATTACHED_PROGRESS_POSTS):
        other.admit(float(n))
    other.admit(3.0, "m1")


def test_what_is_held_of_an_agent_is_bounded() -> None:
    guard = Safeguard()
    for n in range(10 * ATTACHED_POSTS_PER_HOUR):
        guard.mention_opened(f"m{n}")
        guard.admit(n * 3600.0, f"m{n}")
        guard.mention_closed(n * 3600.0, answered=True)
    assert len(guard.posts) == ATTACHED_POSTS_PER_HOUR


# --- presence ------------------------------------------------------------------------------


def test_a_join_with_no_wait_is_away() -> None:
    guard = Safeguard()
    assert guard.present(0.0) is False
    assert guard.present(1e9) is False


def test_present_during_a_wait_however_long() -> None:
    guard = Safeguard()
    guard.wait_opened()
    assert guard.present(0.0) and guard.present(1e9)


def test_present_at_59_seconds_after_its_last_wait_and_away_at_61() -> None:
    guard = Safeguard()
    guard.wait_opened()
    guard.wait_closed(1000.0)
    assert guard.present(1000.0 + 59.0) is True
    assert guard.present(1000.0 + 61.0) is False
    # A wait opened again: present, and counted from the next close.
    guard.wait_opened()
    assert guard.present(5000.0) is True
    guard.wait_closed(5000.0)
    assert guard.present(5059.0) is True and guard.present(5061.0) is False


def test_present_while_one_of_two_waits_is_open() -> None:
    guard = Safeguard()
    guard.wait_opened()
    guard.wait_opened()
    guard.wait_closed(10.0)
    assert guard.present(10_000.0) is True
    guard.wait_closed(20.0)
    assert guard.present(79.0) is True and guard.present(81.0) is False
    # A close heard twice opens nothing.
    guard.wait_closed(30.0)
    assert guard.waits == 0


def test_present_while_it_holds_a_mention_and_60_seconds_after_its_answer() -> None:
    guard = Safeguard()
    guard.wait_opened()
    # Handed a mention, its wait returns: it works, with no wait open.
    guard.mention_opened("m1")
    guard.wait_closed(100.0)
    assert guard.present(100.0 + 500.0) is True
    # Its answer is heard: present 60 s more, time to wait again.
    guard.admit(600.0, "m1")
    guard.mention_closed(600.0, answered=True)
    assert guard.present(659.0) is True and guard.present(661.0) is False


def test_a_mention_never_answered_keeps_it_present_no_longer_than_its_deadline() -> None:
    guard = Safeguard()
    guard.wait_opened()
    guard.mention_opened("m1")
    guard.wait_closed(100.0)
    assert guard.present(699.0) is True
    # Its deadline passed, unanswered: nothing was heard of it since its wait.
    guard.mention_closed(700.0, answered=False)
    assert guard.present(700.0) is False


def test_a_mention_of_an_away_agent_is_refused_in_a_sentence() -> None:
    assert not_attached("@claude-code") == "@claude-code is not attached now: it was not run."
    assert not_attached("claude-code") == NOT_ATTACHED.format(name="claude-code")
