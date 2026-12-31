# Copyright (c) 2025-2026 Datalayer, Inc.
#
# BSD 3-Clause License

"""Wake-ups: a member asks to be told later, and what bounds it.

A member asks to be told later with ``team_wake`` (`tools.team_wake`): in a
delay (``in 20m``), at a time with its timezone, every so often between two
times (``every 10m``), or on a cron rule. The wake-up carries a note the
member wrote for itself. When it is due it is told as an event
(`contract.EVENT_WAKE`) that starts a turn of that member, as a message
would.

A member that is woken needs rules a chat does not:

1. **It belongs to a person.** A wake-up is set in a turn a person started,
   or by a person: its turns run for that person (`WakeUp.person`) and are
   paid by the account the member is run as.
2. **It is bounded.** `WAKE_PENDING` pending per member and
   `WAKE_SESSION_PENDING` per session; a repeating one runs at most once
   every `WAKE_EVERY_S` seconds and ends `WAKE_REPEAT_DAYS` days after it
   was set unless a person renews it.
3. **It is not a chain.** A turn a wake-up starts posts in the session,
   and takes, updates and finishes its member's own items. It holds no
   message of a person: it asks no other agent, assigns no item to one,
   and sets no wake-up (`mentions.chain`).
4. **It is stopped** by its member, by anybody who writes in the session,
   and at once when the person it runs for writes in the session no more.
5. **After a stop of the platform it fires once**, with the time it was
   due (`fire`): never once per missed occurrence.
6. **A native agent that is away is not woken.** The wake-up waits
   (`WakeUp.missed`) and is handed over once at the agent's next wait, its
   latest occurrence only. The same holds for an occurrence whose turn
   waited in line (session mode) and came while the agent was away: the
   turn is refused at once, and the occurrence is kept while the wake-up
   still exists.
7. **A wake-up starts no agent, and no occurrence ends untold.** When it
   comes while its member, an agent the platform runs, is not running,
   the occurrence is lost and the person it belongs to is told once
   (`contract.EVENT_WAKE_LOST`, `WakeUp.lost`). A repeating one keeps its
   next occurrence. An occurrence of a native agent is lost, and told the
   same way, when nothing is left to keep it with (the wake-up fired once
   and its turn waited in line), and when it was handed over and its
   agent was away again as that turn came.
8. **In session mode its turn takes its place in the session's order**,
   like any other turn (`store.TeamStore.claim`): it never runs beside a
   turn that is running.

The schedule itself is carried by the platform's scheduler, given as a
`TeamScheduler`. What is decided here is pure: a schedule read from what a
member said (`parse`), its next occurrence (`next_due`), and what a wake-up
that is due does (`fire`).

**Speed.** The next occurrence of a delay or of an interval is arithmetic;
a cron rule's is found by walking months and days that match, never
minutes. The two limits are one bounded read of a session's pending
wake-ups, `WAKE_SESSION_PENDING` at most (`TeamScheduler.pending`). A tick
asks the scheduler for what is due before now, with a limit
(`TeamScheduler.due_before`): no tick reads every wake-up. A wait asks
nothing of the scheduler unless something may wait for its member, and
then reads the wake-ups it missed alone (`TeamScheduler.missed`).
"""

from __future__ import annotations

import heapq
import re
from datetime import date, datetime, timedelta
from functools import lru_cache
from typing import (
    Awaitable,
    Dict,
    FrozenSet,
    List,
    Literal,
    NamedTuple,
    Optional,
    Protocol,
    Sequence,
    Tuple,
)
from zoneinfo import ZoneInfo

from pydantic import BaseModel, ConfigDict, Field

from .contract import (
    WAKE_EVERY_S,
    WAKE_NOTE_CHARS,
    WAKE_PENDING,
    WAKE_REPEAT_DAYS,
    WAKE_SESSION_PENDING,
)

__all__ = [
    "BAD_CRON",
    "BAD_WHEN",
    "NEVER_DUE",
    "NO_TIMEZONE",
    "TOO_MANY",
    "TOO_MANY_A_SESSION",
    "TOO_OFTEN",
    "BadSchedule",
    "Fired",
    "MemoryScheduler",
    "Schedule",
    "TeamScheduler",
    "WakeUp",
    "fire",
    "first_due",
    "next_due",
    "parse",
    "parse_time",
    "repeat_ends",
]

#: Said of a wake-up that is no delay, time, interval or cron rule.
BAD_WHEN = (
    "A wake-up is set in a delay (in 20m), at a time with its timezone "
    "(2031-03-04T09:00+01:00), every so often (every 10m) or on a cron rule "
    "(0 9 * * 1-5): {said!r} is none of them."
)
#: Said of a time that names no timezone.
NO_TIMEZONE = (
    "A time says its timezone: write its offset (2031-03-04T09:00+01:00) or name "
    "the timezone (Europe/Brussels)."
)
#: Said of a cron rule that cannot be read.
BAD_CRON = "A cron rule has five fields (minute hour day month weekday): {said!r} is not one."
#: Said of a repeating wake-up that would run more than once a minute.
TOO_OFTEN = f"A repeating wake-up runs at most once every {WAKE_EVERY_S // 60} minutes."
#: Said of a wake-up whose time is past, or never comes.
NEVER_DUE = "That wake-up would never be due: its time is past, or never comes."
#: Said to a member that holds `WAKE_PENDING` wake-ups in the session already.
TOO_MANY = f"You hold {WAKE_PENDING} wake-ups pending in this session, the most: end one first."

_UNITS = {"s": 1, "m": 60, "h": 3600, "d": 86400}
_SPAN = re.compile(r"^(\d{1,6})\s*([smhd])$")
_REPEAT_S = WAKE_REPEAT_DAYS * 86400
#: Said when a session holds `WAKE_SESSION_PENDING` wake-ups already.
TOO_MANY_A_SESSION = (
    f"This session holds {WAKE_SESSION_PENDING} wake-ups pending, the most: one has to end first."
)
#: The months a cron rule is searched ahead: a rule that names no day within them never comes.
_CRON_MONTHS = 60


class BadSchedule(ValueError):
    """
    A wake-up that cannot be set, in one sentence for whoever asked.

    Parameters
    ----------
    sentence : str
        Why, and what to write.
    """

    def __init__(self, sentence: str) -> None:
        super().__init__(sentence)
        self.sentence = sentence


class Schedule(BaseModel):
    """
    When a wake-up is due.

    Attributes
    ----------
    kind : str
        ``once`` (a delay or a time), ``every`` (an interval) or ``cron``.
    said : str
        What the member wrote, as it is shown back to it.
    at : float
        ``once``: when it is due, in seconds since the epoch.
    every_s : int
        ``every``: the seconds between two occurrences.
    start : float
        ``every``: its first occurrence. ``cron``: no occurrence is before it.
    end : float
        No occurrence is after it; 0 for none.
    cron : str
        ``cron``: the rule, five fields.
    timezone : str
        ``cron``: the timezone its fields are read in.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    kind: Literal["once", "every", "cron"]
    said: str = ""
    at: float = 0.0
    every_s: int = 0
    start: float = 0.0
    end: float = 0.0
    cron: str = ""
    timezone: str = "UTC"

    @property
    def repeats(self) -> bool:
        """
        Whether it comes more than once.

        Returns
        -------
        bool
            True for an interval or a cron rule.
        """
        return self.kind != "once"


class WakeUp(BaseModel):
    """
    One wake-up of a member in a session.

    Attributes
    ----------
    id : str
        What names it.
    session : str
        The session it was set in.
    member : str
        The ULID of the member it wakes.
    person : str
        The person it runs for: who the member was working for when it set
        it, or the person who set it.
    set_by : str
        Who set it (`store.Caller.key`).
    note : str
        What the member wrote for itself, credentials withheld.
    schedule : Schedule
        When it is due.
    due : float
        Its next occurrence, in seconds since the epoch; 0 for one that has
        none left and waits to be handed over (``missed``).
    missed : float
        For a native agent that was away when it came, or when its turn in
        line came: the time its latest occurrence was due, handed over
        once at the agent's next wait; 0 otherwise.
    lost : float
        For an agent the platform runs that was not running when it came,
        and for a native agent whose occurrence could not be kept or was
        handed over and missed again: the time the occurrence its person
        was told lost was due; 0 once an occurrence woke its member. The
        person is told once, not once per occurrence lost.
    ends : float
        A repeating one: when it ends unless a person renews it; 0 for one
        that comes once.
    created : float
        When it was set.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    id: str
    session: str
    member: str
    person: str = Field(min_length=1)
    set_by: str
    note: str = Field(min_length=1, max_length=WAKE_NOTE_CHARS)
    schedule: Schedule
    due: float
    missed: float = 0.0
    lost: float = 0.0
    ends: float = 0.0
    created: float = 0.0


class Fired(NamedTuple):
    """What a wake-up that is due does."""

    #: The time it was due: what its member is told, however late it is.
    due: float
    #: The wake-up as it is kept after, with its next occurrence; ``None`` when it ended.
    then: Optional[WakeUp]


# --- reading what a member said ----------------------------------------------------------------


def _zone(name: str) -> ZoneInfo:
    """A timezone by its name, or the refusal of one that is none."""
    try:
        return ZoneInfo(name)
    except (KeyError, ValueError, OSError):
        raise BadSchedule(NO_TIMEZONE) from None


def parse_time(said: str, zone: str = "") -> float:
    """
    Read a time with its timezone.

    Parameters
    ----------
    said : str
        An ISO 8601 time: with its offset (``2031-03-04T09:00+01:00``,
        ``...Z``), or with none when ``zone`` names its timezone.
    zone : str
        A timezone's name (``Europe/Brussels``), ``""`` for none.

    Returns
    -------
    float
        The time, in seconds since the epoch.

    Raises
    ------
    BadSchedule
        It is no time, or it says no timezone.
    """
    text = said.strip()
    if text[-1:] in ("Z", "z"):
        text = text[:-1] + "+00:00"
    try:
        read = datetime.fromisoformat(text)
    except ValueError:
        raise BadSchedule(BAD_WHEN.format(said=said)) from None
    if read.tzinfo is None:
        if not zone:
            raise BadSchedule(NO_TIMEZONE)
        read = read.replace(tzinfo=_zone(zone))
    return read.timestamp()


def _numbers(field: str, low: int, high: int) -> FrozenSet[int]:
    """The numbers one field of a cron rule names."""
    found: set[int] = set()
    for part in field.split(","):
        span, _, step = part.partition("/")
        every = int(step) if step else 1
        if every < 1:
            raise ValueError(part)
        if span == "*":
            first, last = low, high
        else:
            first_said, dash, last_said = span.partition("-")
            first = int(first_said)
            last = int(last_said) if dash else (high if step else first)
        if not low <= first <= last <= high:
            raise ValueError(part)
        found.update(range(first, last + 1, every))
    return frozenset(found)


class _Cron(NamedTuple):
    """A cron rule, read."""

    minutes: Tuple[int, ...]
    hours: Tuple[int, ...]
    days: FrozenSet[int]
    months: FrozenSet[int]
    weekdays: FrozenSet[int]
    #: Whether the rule names days of the month, and days of the week.
    any_day: bool
    any_weekday: bool

    def on(self, day: date) -> bool:
        """Whether the rule runs that day: either of its days when it names both."""
        in_month = day.day in self.days
        in_week = (day.weekday() + 1) % 7 in self.weekdays
        if self.any_day or self.any_weekday:
            return in_month and in_week
        return in_month or in_week


@lru_cache(maxsize=256)
def _cron(rule: str) -> _Cron:
    """Read a cron rule of five fields; raise `BadSchedule` for anything else."""
    fields = rule.split()
    try:
        if len(fields) != 5:
            raise ValueError(rule)
        minute, hour, day, month, weekday = fields
        weekdays = frozenset(n % 7 for n in _numbers(weekday, 0, 7))
        return _Cron(
            tuple(sorted(_numbers(minute, 0, 59))),
            tuple(sorted(_numbers(hour, 0, 23))),
            _numbers(day, 1, 31),
            _numbers(month, 1, 12),
            weekdays,
            day.startswith("*"),
            weekday.startswith("*"),
        )
    except ValueError:
        raise BadSchedule(BAD_CRON.format(said=rule)) from None


def _next_cron(rule: str, zone: str, after: float) -> Optional[float]:
    """The first occurrence of a cron rule after a time; ``None`` when none comes."""
    cron = _cron(rule)
    tz = _zone(zone)
    at = datetime.fromtimestamp(after, tz).replace(second=0, microsecond=0) + timedelta(minutes=1)
    day, hour, minute = at.date(), at.hour, at.minute
    months = 0
    while months <= _CRON_MONTHS:
        if day.month not in cron.months:
            # A month the rule does not name is stepped over whole, never day by day.
            day = date(day.year + day.month // 12, day.month % 12 + 1, 1)
            hour = minute = 0
            months += 1
            continue
        if cron.on(day):
            for h in cron.hours:
                if h < hour:
                    continue
                for m in cron.minutes:
                    if h == hour and m < minute:
                        continue
                    found = datetime(day.year, day.month, day.day, h, m, tzinfo=tz).timestamp()
                    if found > after:
                        return found
        following = day + timedelta(days=1)
        if following.month != day.month:
            months += 1
        day, hour, minute = following, 0, 0
    return None


def _closer(minutes: Sequence[int]) -> bool:
    """Whether two of an hour's minutes are closer than `WAKE_EVERY_S`, the hour's turn included."""
    gaps = [later - sooner for sooner, later in zip(minutes, minutes[1:])]
    gaps.append(minutes[0] + 60 - minutes[-1])
    return min(gaps) * 60 < WAKE_EVERY_S


def parse(when: str, *, now: float, start: str = "", end: str = "", timezone: str = "") -> Schedule:
    """
    Read when a wake-up is due, from what a member said.

    Parameters
    ----------
    when : str
        A delay (``in 20m``: ``s``, ``m``, ``h`` or ``d``), a time with its
        timezone (``2031-03-04T09:00+01:00``), an interval (``every 10m``)
        or a cron rule (``0 9 * * 1-5``).
    now : float
        The time, in seconds since the epoch.
    start : str
        For an interval or a cron rule: the time before which it does not
        run, ``""`` for now.
    end : str
        For an interval or a cron rule: the time after which it does not
        run, ``""`` for none.
    timezone : str
        The timezone of a time written with no offset, and of a cron rule's
        fields; ``""`` for none. A cron rule names one.

    Returns
    -------
    Schedule
        The schedule.

    Raises
    ------
    BadSchedule
        It is none of the four, a time says no timezone, or an interval is
        under `WAKE_EVERY_S`.
    """
    said = " ".join(when.split())
    low = said.lower()
    begins = parse_time(start, timezone) if start.strip() else 0.0
    ends = parse_time(end, timezone) if end.strip() else 0.0
    if low.startswith("in "):
        span = _SPAN.match(low[3:].strip())
        if span is None:
            raise BadSchedule(BAD_WHEN.format(said=when))
        return Schedule(kind="once", said=said, at=now + int(span.group(1)) * _UNITS[span.group(2)])
    if low.startswith("every "):
        span = _SPAN.match(low[6:].strip())
        if span is None:
            raise BadSchedule(BAD_WHEN.format(said=when))
        every = int(span.group(1)) * _UNITS[span.group(2)]
        if every < WAKE_EVERY_S:
            raise BadSchedule(TOO_OFTEN)
        if ends and begins and ends < begins:
            raise BadSchedule(NEVER_DUE)
        return Schedule(
            kind="every", said=said, every_s=every, start=begins or now + every, end=ends
        )
    if len(said.split()) == 5:
        if not timezone:
            raise BadSchedule(NO_TIMEZONE)
        _zone(timezone)
        cron = _cron(said)
        if len(cron.minutes) > 1 and _closer(cron.minutes):
            raise BadSchedule(TOO_OFTEN)
        return Schedule(
            kind="cron", said=said, cron=said, timezone=timezone, start=begins, end=ends
        )
    return Schedule(kind="once", said=said, at=parse_time(said, timezone))


# --- what is decided ---------------------------------------------------------------------------


def next_due(schedule: Schedule, after: float) -> Optional[float]:
    """
    Say the first occurrence of a schedule after a time.

    Arithmetic for a delay, a time and an interval; a walk of the months
    and days a cron rule names, never of its minutes.

    Parameters
    ----------
    schedule : Schedule
        The schedule.
    after : float
        The time, in seconds since the epoch: an occurrence at that time is
        not after it.

    Returns
    -------
    float or None
        The occurrence; ``None`` when none comes.
    """
    if schedule.kind == "once":
        return schedule.at if schedule.at > after else None
    if schedule.kind == "every":
        if after < schedule.start:
            found = schedule.start
        else:
            found = (
                schedule.start
                + (int((after - schedule.start) // schedule.every_s) + 1) * schedule.every_s
            )
    else:
        # A minute before its start: an occurrence at the start itself is one.
        cron = _next_cron(schedule.cron, schedule.timezone, max(after, schedule.start - 60))
        if cron is None:
            return None
        found = cron
    if schedule.end and found > schedule.end:
        return None
    return found


def first_due(schedule: Schedule, now: float) -> float:
    """
    Say when a schedule that is set now is first due.

    Parameters
    ----------
    schedule : Schedule
        The schedule.
    now : float
        The time, in seconds since the epoch.

    Returns
    -------
    float
        Its first occurrence after now.

    Raises
    ------
    BadSchedule
        Its time is past, or never comes.
    """
    found = next_due(schedule, now)
    if found is None:
        raise BadSchedule(NEVER_DUE)
    return found


def repeat_ends(schedule: Schedule, since: float) -> float:
    """
    Say when a repeating wake-up ends unless a person renews it.

    Parameters
    ----------
    schedule : Schedule
        The schedule.
    since : float
        When it was set, or renewed.

    Returns
    -------
    float
        `WAKE_REPEAT_DAYS` days after; 0 for a wake-up that comes once.
    """
    return since + _REPEAT_S if schedule.repeats else 0.0


def fire(wake: WakeUp, now: float) -> Optional[Fired]:
    """
    Say what a wake-up does now.

    A wake-up that is due fires once, with the time it was due, however
    many of its occurrences passed while nothing ran: its next occurrence
    is the first after now.

    Parameters
    ----------
    wake : WakeUp
        The wake-up.
    now : float
        The time, in seconds since the epoch.

    Returns
    -------
    Fired or None
        ``None`` for a wake-up that is not due. Else the time it was due,
        and the wake-up as it is kept after: ``None`` once it came for the
        last time or passed its end.
    """
    if not wake.due or wake.due > now:
        return None
    if wake.ends and wake.due > wake.ends:
        # Past its end with nobody to renew it: it is not told, and it ends.
        return Fired(wake.due, None)
    following = next_due(wake.schedule, now)
    if following is None or (wake.ends and following > wake.ends):
        return Fired(wake.due, None)
    return Fired(wake.due, wake.model_copy(update={"due": following}))


# --- the scheduler -----------------------------------------------------------------------------


class TeamScheduler(Protocol):
    """Where wake-ups are kept and found when due: the platform's scheduler. Reads are bounded."""

    def set(self, wake: WakeUp) -> Awaitable[None]:
        """Keep a wake-up, or what changed of it (its next occurrence, its end).

        Also what is kept for a native agent that is away (``missed``) and
        that its person was told an occurrence lost (``lost``). Both are
        written while a wake-up fires (`tools.wakes_due`) and outside it:
        when a turn of the wake-up that waited in line did not run
        (``missed`` set for a native agent that was away, ``lost``
        otherwise), with nothing else of the wake-up changed. A wake-up
        set with ``missed`` is among `missed` from then on, until it is
        set again with ``missed`` 0 or ended.
        """
        ...

    def get(self, wake_id: str) -> Awaitable[Optional[WakeUp]]:
        """Say a wake-up, by its id."""
        ...

    def pending(self, address: str, member: str = "", *, limit: int) -> Awaitable[List[WakeUp]]:
        """Say the wake-ups a session holds, soonest first, ``limit`` at most: one bounded read.

        Those of every member of the session when ``member`` is ``""``:
        what a person lists, what the session's card shows and what the
        two limits are counted on. Those of one member when it is named.
        A wake-up kept for a member that was away (``missed``) is among
        them: it holds its place until it is handed over.
        """
        ...

    def missed(self, address: str, member: str) -> Awaitable[List[WakeUp]]:
        """Say the wake-ups kept for a member that was away: those with ``missed`` set.

        One keyed read, `WAKE_PENDING` at most. Asked at a member's wait
        only when something may wait for it: never on a wait of a member
        that was present.
        """
        ...

    def end(self, wake_id: str) -> Awaitable[bool]:
        """End a wake-up; whether one was held."""
        ...

    def end_all(self, address: str, *, person: str = "") -> Awaitable[int]:
        """End the wake-ups of a session, or those that run for one person in it: how many."""
        ...

    def due_before(self, at: float, limit: int) -> Awaitable[List[WakeUp]]:
        """Say the wake-ups due at a time or before, soonest first, ``limit`` at most.

        A wake-up with no occurrence left (``due`` 0) is never due.
        """
        ...


class MemoryScheduler:
    """
    Wake-ups held in one process.

    A member's wake-ups are in a table of their own, a session's ids in a
    set, and what is due is read from a heap: nothing is scanned.
    """

    def __init__(self) -> None:
        self._held: Dict[str, WakeUp] = {}
        self._of: Dict[Tuple[str, str], Dict[str, None]] = {}
        self._in: Dict[str, Dict[str, None]] = {}
        #: (due, id), soonest first; an entry that no longer says its wake-up's time is skipped.
        self._due: List[Tuple[float, str]] = []

    async def set(self, wake: WakeUp) -> None:
        """
        Keep a wake-up, or what changed of it.

        Parameters
        ----------
        wake : WakeUp
            The wake-up.
        """
        self._held[wake.id] = wake
        self._of.setdefault((wake.session, wake.member), {})[wake.id] = None
        self._in.setdefault(wake.session, {})[wake.id] = None
        if wake.due:
            heapq.heappush(self._due, (wake.due, wake.id))

    async def get(self, wake_id: str) -> Optional[WakeUp]:
        """
        Say a wake-up.

        Parameters
        ----------
        wake_id : str
            Its id.

        Returns
        -------
        WakeUp or None
            ``None`` for one not held.
        """
        return self._held.get(wake_id)

    async def pending(self, address: str, member: str = "", *, limit: int) -> List[WakeUp]:
        """
        Say the wake-ups a session holds.

        Parameters
        ----------
        address : str
            The session.
        member : str
            Only those of this member; those of every member when ``""``.
        limit : int
            How many at most.

        Returns
        -------
        list of WakeUp
            Soonest first.
        """
        ids = self._of.get((address, member), {}) if member else self._in.get(address, {})
        return sorted((self._held[wake_id] for wake_id in ids), key=lambda wake: wake.due)[:limit]

    async def missed(self, address: str, member: str) -> List[WakeUp]:
        """
        Say the wake-ups kept for a member that was away.

        Parameters
        ----------
        address : str
            The session.
        member : str
            The member.

        Returns
        -------
        list of WakeUp
            Those with ``missed`` set.
        """
        held = (self._held[wake_id] for wake_id in self._of.get((address, member), {}))
        return [wake for wake in held if wake.missed]

    async def end(self, wake_id: str) -> bool:
        """
        End a wake-up.

        Parameters
        ----------
        wake_id : str
            Its id.

        Returns
        -------
        bool
            Whether one was held.
        """
        wake = self._held.pop(wake_id, None)
        if wake is None:
            return False
        self._of.get((wake.session, wake.member), {}).pop(wake_id, None)
        self._in.get(wake.session, {}).pop(wake_id, None)
        return True

    async def end_all(self, address: str, *, person: str = "") -> int:
        """
        End the wake-ups of a session.

        Parameters
        ----------
        address : str
            The session.
        person : str
            Only those that run for this person; every one when ``""``.

        Returns
        -------
        int
            How many were ended.
        """
        ended = 0
        for wake_id in list(self._in.get(address, {})):
            if not person or self._held[wake_id].person == person:
                ended += await self.end(wake_id)
        return ended

    async def due_before(self, at: float, limit: int) -> List[WakeUp]:
        """
        Say the wake-ups due at a time or before.

        Parameters
        ----------
        at : float
            The time, in seconds since the epoch.
        limit : int
            How many at most.

        Returns
        -------
        list of WakeUp
            Soonest first.
        """
        found: List[WakeUp] = []
        again: List[Tuple[float, str]] = []
        while self._due and self._due[0][0] <= at and len(found) < limit:
            due, wake_id = heapq.heappop(self._due)
            wake = self._held.get(wake_id)
            if wake is not None and wake.due == due and (due, wake_id) not in again:
                found.append(wake)
                again.append((due, wake_id))
        # What was found stays due until it is set again with its next occurrence, or ended.
        for entry in again:
            heapq.heappush(self._due, entry)
        return found
