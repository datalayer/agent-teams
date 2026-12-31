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

**Presence.** An attached agent is present while it waits for a mention
(its ``session_wait``, a hook's ``agent sessions wait``, a driver's: each
said open and closed by its bridge, `contract.WAIT_FRAME`), while it holds
a mention handed to it, and for `ATTACHED_PRESENT_S` after the last of
these: its last wait closed, or its answer posted. A bridge that is up with
nobody waiting says no wait, so its socket alone makes nobody present; for
the clients that are pushed their mentions and call no wait
(`contract.SOCKET_WAITS`: Claude Code, as a channel) the runtime counts the
socket as the wait. Its join and its token's life say nothing of it. An
agent not present is away: it is listed so, and a mention of it is refused
at once (`not_attached`), never held.

**What waited.** A wake-up or a ready item that comes for an agent that is
away is kept for its next wait. So that a wait asks for it only when there
may be some, the safeguard remembers that something was kept
(`something_waits`), and a wait reads what was kept only then, or when the
agent was away before it (`may_have_waited`): its first wait in this
process included, so nothing kept before a restart is lost. The wait of an
agent that was present all along reads nothing more than its next message.

**Cost.** Nothing is read but the object: `check` is a few comparisons, `admit` those and
one append to a deque of `ATTACHED_POSTS_PER_HOUR` times at most; `present`
compares one time with the clock. No timer, no task and no store. Every
call is given the time (a monotonic clock's, the same one for an agent's
life), so a test says it. What is held is lost with the process, which only
opens the hour again.

**A person's messages.** One person sends agents `PERSON_MESSAGES_PER_MINUTE`
messages a minute at most (`PersonRate`), every hop of a chain counted on
the person it runs for: held the same way, in memory, given the time.
"""

from __future__ import annotations

from collections import deque

from .contract import (
    ATTACHED_POSTS_PER_HOUR,
    ATTACHED_POSTS_PER_MINUTE,
    ATTACHED_PRESENT_S,
    ATTACHED_PROGRESS_POSTS,
    PERSON_MESSAGES_PER_MINUTE,
)

__all__ = [
    "MENTION_ANSWERED",
    "NOT_ATTACHED",
    "NO_MENTION",
    "OTHER_MENTION",
    "PROGRESS_SPENT",
    "TOO_MANY_AN_HOUR",
    "TOO_MANY_A_MINUTE",
    "TOO_MANY_MESSAGES",
    "PersonRate",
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

#: Said to whoever sends agents more messages than a person's minute holds.
TOO_MANY_MESSAGES = (
    "A person sends {most} messages to agents a minute at most: try again in {seconds} seconds."
)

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

    __slots__ = ("answered", "closed_at", "mention", "posts", "progress", "waited", "waits")

    def __init__(self) -> None:
        #: The waits it holds open now.
        self.waits = 0
        #: When it was heard last with no wait open: its last wait closed,
        #: or its answer posted; never, until one was.
        self.closed_at = float("-inf")
        #: The mention open for it, ``""`` for none.
        self.mention = ""
        #: Whether the mention open last was answered.
        self.answered = False
        #: The progress posts made on the open mention.
        self.progress = 0
        #: When it posted, oldest first: the last `ATTACHED_POSTS_PER_HOUR` at most.
        self.posts: deque[float] = deque(maxlen=ATTACHED_POSTS_PER_HOUR)
        #: Whether something was kept for it while it was away, to hand over at its next wait.
        self.waited = False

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
        Whether the agent is present: a wait open, a mention it holds, or
        its last wait closed (or its answer posted) less than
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
        return self.waits > 0 or bool(self.mention) or now - self.closed_at < ATTACHED_PRESENT_S

    # --- what waited while it was away -----------------------------------------------------

    def something_waits(self) -> None:
        """Something was kept for the agent while it was away: its next wait hands it over."""
        self.waited = True

    def may_have_waited(self, now: float) -> bool:
        """
        Whether something may wait for the agent, asked as it opens a wait.

        Something is kept only for an agent that is away, so nothing waits
        for one that was present all along: its wait reads nothing more.
        Read from memory; asking it forgets what was kept.

        Parameters
        ----------
        now : float
            The time, in seconds, before the wait is counted open.

        Returns
        -------
        bool
            True when something was kept for it, or when it was away (its
            first wait here included).
        """
        waited, self.waited = self.waited, False
        return waited or not self.present(now)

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

    def mention_closed(self, now: float, answered: bool) -> None:
        """
        The open mention ended: answered, or its deadline passed.

        Parameters
        ----------
        now : float
            The time, in seconds.
        answered : bool
            Whether the agent answered it: its answer was heard now, so it
            stays present `ATTACHED_PRESENT_S` more, the time to wait again.
            A deadline passed says nothing of it.
        """
        self.mention = ""
        self.answered = answered
        if answered and now > self.closed_at:
            self.closed_at = now

    def check(self, now: float, reply: str = "") -> None:
        """
        Say whether one post of the agent would be admitted now, counting
        nothing: what a post is asked before anything is done with its
        text, and again by `admit` where it is kept.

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
            posts are.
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

    def admit(self, now: float, reply: str = "") -> None:
        """
        Admit one post of the agent, and count it: called where the post
        is kept, with nothing awaited between the two, so what is counted
        is what was posted. An answer closes its mention there too
        (`mention_closed`).

        Parameters
        ----------
        now : float
            The time, in seconds.
        reply : str
            The mention the post answers, ``""`` for a progress post.

        Raises
        ------
        PostRefused
            What `check` refuses. Nothing is counted then.
        """
        self.check(now, reply)
        self.posts.append(now)
        if not reply:
            self.progress += 1


class PersonRate:
    """The messages one person sends to agents, a minute: `PERSON_MESSAGES_PER_MINUTE` at most.

    Held in memory by the server that delivers the messages, one per person.
    Every hop of a chain counts on the person the chain runs for. `check`
    counts nothing, `admit` counts: a refused message counts for nothing.
    """

    __slots__ = ("sent",)

    def __init__(self) -> None:
        #: When the person's last messages were sent, oldest first.
        self.sent: deque[float] = deque(maxlen=PERSON_MESSAGES_PER_MINUTE)

    def check(self, now: float) -> None:
        """
        Say whether one more message of the person would be sent now, counting nothing.

        Parameters
        ----------
        now : float
            The time, in seconds.

        Raises
        ------
        PostRefused
            The minute's messages are sent: the sentence says when to try again.
        """
        sent = self.sent
        if len(sent) >= PERSON_MESSAGES_PER_MINUTE and now - sent[0] < 60.0:
            wait = max(1, int(60.0 - (now - sent[0]) + 0.999))
            raise PostRefused(
                TOO_MANY_MESSAGES.format(most=PERSON_MESSAGES_PER_MINUTE, seconds=wait)
            )

    def admit(self, now: float) -> None:
        """
        Count one message of the person.

        Parameters
        ----------
        now : float
            The time, in seconds.

        Raises
        ------
        PostRefused
            What `check` refuses. Nothing is counted then.
        """
        self.check(now)
        self.sent.append(now)
