"""What a job or routine is worth at a given moment, and when it closes. No storage.

All datetimes here are naive local time; the caller converts to the household's time zone.
Cutoffs are exclusive: at exactly 18:00 a "before 18:00" bonus is already gone.
"""

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta


def midnight_after(on_date: date) -> datetime:
    return datetime.combine(on_date + timedelta(days=1), time())


@dataclass(frozen=True)
class Timed:
    """The time rules a job and a routine share."""

    quick_bonus: int = 0
    quick_until: time | None = None
    due: time | None = None  # None closes at midnight

    def __post_init__(self):
        if self.quick_bonus < 0:
            raise ValueError("The quick bonus cannot be negative.")
        if self.quick_bonus and self.quick_until is None:
            raise ValueError("A quick bonus needs a time to finish before.")
        if self.quick_until and self.due and self.quick_until > self.due:
            raise ValueError("The quick bonus cannot end after the due time.")

    def is_quick(self, on_date: date, when: datetime) -> bool:
        return (self.quick_bonus > 0 and self.quick_until is not None
                and when < datetime.combine(on_date, self.quick_until))

    def closes_at(self, on_date: date) -> datetime:
        return datetime.combine(on_date, self.due) if self.due else midnight_after(on_date)


@dataclass(frozen=True)
class Task(Timed):
    points: int = 0
    miss_penalty: int = 0

    def __post_init__(self):
        super().__post_init__()
        if self.points < 0:
            raise ValueError("Stars cannot be negative.")
        if self.miss_penalty < 0:
            raise ValueError("Write the stars lost as a positive number.")
        if self.miss_penalty and self.due is None:
            raise ValueError("Losing stars for a missed job needs a due time.")

    def value_at(self, on_date: date, when: datetime) -> int:
        return self.points + (self.quick_bonus if self.is_quick(on_date, when) else 0)


@dataclass(frozen=True)
class Routine(Timed):
    def bonus_for(self, on_date: date, tap_times: Iterable[datetime]) -> int:
        """The bonus earned once every step is done, given when each was tapped."""
        quick = all(self.is_quick(on_date, t) for t in tap_times)
        return self.quick_bonus if quick else 0
