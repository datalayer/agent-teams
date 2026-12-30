# Copyright (c) 2025-2026 Datalayer, Inc.
#
# BSD 3-Clause License

"""What holds an attached agent in a session: its posts, and its presence.

A person's own agent (Claude Code, Codex, Copilot) runs on its person's
machine, where nothing of Datalayer limits it. The runtime that holds the
session keeps one `Safeguard` per attached agent and session, in memory, and
asks it where a post is admitted and where its roster is read:

**Posts.** An attached agent posts only on a mention handed to it
(`mention_opened`): one answer (a post naming the mention) and at most
`ATTACHED_PROGRESS_POSTS` posts before it. With no mention open, a post is
refused; a new mention opens the count again. Across mentions it posts at
most `ATTACHED_POSTS_PER_MINUTE` a minute and `ATTACHED_POSTS_PER_HOUR` an
hour. A refusal (`PostRefused`, 429) is one sentence the agent reads; nobody
in the session is told. A refused post counts for nothing.

**Presence.** An attached agent is present while it holds a wait open on
the session (its bridge's subscription to the session, which its
``session_wait`` reads), and for `ATTACHED_PRESENT_S` after its last one
closed: a bridge that connects again in that time never left. Its join and
its token's life say nothing of it. An agent not present is away: it is
listed so, and a mention of it is refused at once (`not_attached`), never
held.

**Cost.** Nothing is read but the object: `admit` is a few comparisons and
one append to a deque of `ATTACHED_POSTS_PER_HOUR` times at most; `present`
compares one time with the clock. No timer, no task and no store. Every
call is given the time (a monotonic clock's, the same one for an agent's
life), so a test says it. What is held is lost with the process, which only
opens the hour again.
"""

from __future__ import annotations

from collections import deque

from .contract import (
    ATTACHED_POSTS_PER_HOUR,
    ATTACHED_POSTS_PER_MINUTE,
    ATTACHED_PRESENT_S,
    ATTACHED_PROGRESS_POSTS,
)

__all__ = [
    "MENTION_ANSWERED",
    "NOT_ATTACHED",
    "NO_MENTION",
    "OTHER_MENTION",
    "PROGRESS_SPENT",
    "TOO_MANY_AN_HOUR",
    "TOO_MANY_A_MINUTE",
    "PostRefused",
    "Safeguard",
    "not_attached",
]

#: Said to an attached agent that posts once its mention is answered.
MENTION_ANSWERED = "This mention is answered: wait for the next one."

#: Said to an attached agent that posts while no mention of it is open.
NO_MENTION = "No mention of you is open: wait for the next one."

#: Said to an attached agent that answers another mention than the one it holds.
OTHER_MENTION = "That mention is open no more: answer the one you hold, or wait for the next one."

#: Said to an attached agent past its progress posts on a mention.
PROGRESS_SPENT = (
    "This mention has its {most} progress posts: answer it (reply_to), or wait for the next one."
)

#: Said to an attached agent past its posts of the minute, and of the hour.
TOO_MANY_A_MINUTE = "An attached agent posts {most} messages a minute at most."
TOO_MANY_AN_HOUR = "An attached agent posts {most} messages an hour at most."

#: Said to whoever mentions an attached agent that is away.
NOT_ATTACHED = "@{name} is not attached now: it was not run."


def not_attached(mention: str) -> str:
    """
    Say an attached agent a person mentions is away.

    Parameters
    ----------
    mention : str
        How it is mentioned, with or without its ``@``.

    Returns
    -------
    str
        ``"@claude-code is not attached now: it was not run."``.
    """
    return NOT_ATTACHED.format(name=str(mention).lstrip("@"))


class PostRefused(Exception):
    """
    A post an attached agent may not make now, in one sentence it reads.

    Parameters
    ----------
    sentence : str
        Why, and what to do.
    """

    #: The HTTP status the post is refused with.
    status = 429

    def __init__(self, sentence: str) -> None:
        super().__init__(sentence)
        self.sentence = sentence


class Safeguard:
    """One attached agent in one session: what it may post, and whether it is present.

    Held by the runtime beside the agent's entry in the session (so a post
    reads it with the entry, and it is dropped with it when the agent leaves
    or the session ends).
    """

    __slots__ = ("answered", "closed_at", "mention", "posts", "progress", "waits")

    def __init__(self) -> None:
        #: The waits it holds open now.
        self.waits = 0
        #: When its last wait closed; never, until one did.
        self.closed_at = float("-inf")
        #: The mention open for it, ``""`` for none.
        self.mention = ""
        #: Whether the mention open last was answered.
        self.answered = False
        #: The progress posts made on the open mention.
        self.progress = 0
        #: When it posted, oldest first: the last `ATTACHED_POSTS_PER_HOUR` at most.
        self.posts: deque[float] = deque(maxlen=ATTACHED_POSTS_PER_HOUR)

    # --- presence --------------------------------------------------------------------------

    def wait_opened(self) -> None:
        """A wait of the agent opened: it is present until its last one closes."""
        self.waits += 1

    def wait_closed(self, now: float) -> None:
        """
        A wait of the agent closed.

        Parameters
        ----------
        now : float
            The time, in seconds.
        """
        if self.waits <= 0:
            return
        self.waits -= 1
        if self.waits == 0:
            self.closed_at = now

    def present(self, now: float) -> bool:
        """
        Whether the agent is present: a wait open, or one closed less than
        `ATTACHED_PRESENT_S` ago.

        Parameters
        ----------
        now : float
            The time, in seconds, of the clock `wait_closed` was given.

        Returns
        -------
        bool
            False for an agent that is away.
        """
        return self.waits > 0 or now - self.closed_at < ATTACHED_PRESENT_S

    # --- posts -----------------------------------------------------------------------------

    def mention_opened(self, uid: str) -> None:
        """
        A mention was handed to the agent: it may answer it, after
        `ATTACHED_PROGRESS_POSTS` progress posts at most.

        Parameters
        ----------
        uid : str
            The mention's uid.
        """
        self.mention = uid
        self.answered = False
        self.progress = 0

    def mention_closed(self, answered: bool) -> None:
        """
        The open mention ended: answered, or its deadline passed.

        Parameters
        ----------
        answered : bool
            Whether the agent answered it.
        """
        self.mention = ""
        self.answered = answered

    def admit(self, now: float, reply: str = "") -> None:
        """
        Admit one post of the agent, and count it.

        Parameters
        ----------
        now : float
            The time, in seconds.
        reply : str
            The mention the post answers, ``""`` for a progress post.

        Raises
        ------
        PostRefused
            No mention is open, the post answers another one, the progress
            posts of the mention are spent, or the minute's or the hour's
            posts are. Nothing is counted then.
        """
        if not self.mention:
            raise PostRefused(MENTION_ANSWERED if self.answered else NO_MENTION)
        if reply and reply != self.mention:
            raise PostRefused(OTHER_MENTION)
        if not reply and self.progress >= ATTACHED_PROGRESS_POSTS:
            raise PostRefused(PROGRESS_SPENT.format(most=ATTACHED_PROGRESS_POSTS))
        posts = self.posts
        made = len(posts)
        if made >= ATTACHED_POSTS_PER_MINUTE and now - posts[-ATTACHED_POSTS_PER_MINUTE] < 60.0:
            raise PostRefused(TOO_MANY_A_MINUTE.format(most=ATTACHED_POSTS_PER_MINUTE))
        if made >= ATTACHED_POSTS_PER_HOUR and now - posts[0] < 3600.0:
            raise PostRefused(TOO_MANY_AN_HOUR.format(most=ATTACHED_POSTS_PER_HOUR))
        posts.append(now)
        if not reply:
            self.progress += 1
