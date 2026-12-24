"""Turn one plain sentence into a reminder.

"take the bins out every tuesday at 7pm" -> title, first due time, repeat rule.

A small explicit grammar rather than dateparser, which silently misreads
everyday phrases ("friday at 6" becomes the 17th of June). Nothing here fails
for want of a time: a missing one is filled in and flagged through `assumed`,
and every caller shows the result back with one-tap ways to change it.
"""

import re
from dataclasses import dataclass
from datetime import datetime, timedelta

from dateutil.relativedelta import relativedelta
from dateutil.rrule import rrulestr

from app.errors import InvalidRecurrence, InvalidTime
from app.logic import WEEKDAY_CODES
from app.timeutil import from_local_naive, to_local_naive, utcnow

DEFAULT_HOUR = 9
PARTS_OF_DAY = {"morning": 9, "noon": 12, "lunchtime": 12, "lunch": 12, "afternoon": 14,
                "evening": 18, "night": 20, "tonight": 20, "midnight": 0}

# Where a recognised phrase is cut out of the sentence this is left behind, so
# later patterns can tell "next to a time phrase" from "in the middle of a title".
CUT = "\x00"

_DAY_FULL = r"(?:mon|tues|wednes|thurs|fri|satur|sun)days?"
_DAY_SHORT = r"(?:mon|tues?|weds?|thu(?:rs?)?|fri|sat|sun)"
_DAY = rf"(?:{_DAY_FULL}|{_DAY_SHORT})"
_DAY_LIST = rf"{_DAY}(?:\s*(?:,|&|/|\band\b|,\s*and\b)\s*{_DAY})*"
_MONTHS = ("jan", "feb", "mar", "apr", "may", "jun",
           "jul", "aug", "sep", "oct", "nov", "dec")
_MONTH = (r"(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|"
          r"aug(?:ust)?|sept?(?:ember)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)")
_COUNT_WORDS = {"a": 1, "an": 1, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5,
                "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10, "eleven": 11, "twelve": 12, "other": 2,
                "couple": 2, "a couple": 2, "a couple of": 2}
_COUNT = r"(?:\d{1,4}|a\s+couple(?:\s+of)?|an?|one|two|three|four|five|six|seven|eight|nine|ten)"
_FREQ = {"day": "DAILY", "week": "WEEKLY", "month": "MONTHLY", "year": "YEARLY"}
_STEP = {"DAILY": "days", "WEEKLY": "weeks", "MONTHLY": "months", "YEARLY": "years"}


def _rx(pattern: str) -> re.Pattern:
    return re.compile(pattern, re.IGNORECASE)


_LEAD = _rx(r"^\s*(?:please\s+)?(?:(?:can|could)\s+you\s+)?(?:please\s+)?"
            r"(?:remind\s+me|set\s+a\s+reminder|reminder)\b\s*:?\s*")
_FILLER = _rx(r"^(?:to|that|about|for)\s+")

_AFTER_DONE = _rx(r"\bafter\s+(?:i(?:'ve|\s+have|'m)?\s+)?"
                  r"(?:finish(?:ed)?|complete[d]?|do|did|done)(?:\s+it)?\b")
_TOO_OFTEN = _rx(r"\b(?:every|each)\s+(?:\d+\s*|other\s+|half\s+)?(?:an?\s+)?"
                 r"(?:min(?:ute)?s?|hours?|hrs?)\b|\bhourly\b")
_TOO_OFTEN_MESSAGE = ("The most often a reminder can repeat is every day. For a short burst, "
                      "say how many times too, like “every 10 minutes, 8 times”.")

# A gap of minutes or hours is not a repeat rule: it is how soon to ask again
# about the same thing, and it needs a number of times (or "until done").
# Stored as retry_interval_min / max_retries.
_GAP_COUNT = (r"(\d{1,4}|half(?:\s+an?)?|other|a\s+couple(?:\s+of)?|an?|"
              r"one|two|three|four|five|six|seven|eight|nine|ten)")
_GAP_UNIT = r"(min(?:ute)?s?|m|hours?|hrs?|h)\b"
_GAP = _rx(rf"\b(?:every|each)\s+(?:{_GAP_COUNT}\s*)?{_GAP_UNIT}(?:\s+apart\b)?"
           rf"|\b{_GAP_COUNT}[\s-]*{_GAP_UNIT}\s+apart\b"
           rf"|\b(?:at|in)\s+{_GAP_COUNT}[\s-]*{_GAP_UNIT}[\s-]*intervals\b"
           r"|\bhourly\b")
_NAG_TIMES = _rx(r"\b(?:(?:a\s+)?total\s+of\s+)?"
                 r"(?:(\d{1,4}|a\s+couple(?:\s+of)?|one|two|three|four|five|six|seven|eight|"
                 r"nine|ten|eleven|twelve)\s*(?:more\s+|separate\s+)?"
                 r"(?:x|times?|reminders?|nags?|pings?|alerts?|messages?|notifications?)|twice)\b"
                 r"(?:\s+(?:in\s+)?total\b)?")
_UNTIL_DONE = _rx(r"\b(?:un)?til\s+(?:(?:i(?:'ve|\s+have|'m)?|it(?:'s|\s+is))\s+)?"
                  r"(?:done|do|did|finish(?:ed)?|answer|respond|reply|acknowledge|ack)"
                  r"(?:\s+it)?\b")
# Words that only glued the phrases above to the sentence.
_THEN_STOP = _rx(rf"{CUT}[\s,;.]*(?:and\s+then|then|and)\s+(?:stop|quit)\b"
                 rf"(?=\s*(?:$|[.,!]|{CUT}|after\s+that\b|today\b|tonight\b|tomorrow\b))")
_NAG_GLUE = _rx(r"\b(?:(?:and\s+)?(?:then\s+)?(?:(?:remind|nag|ping|text|alert|notify|bug)\s+me|"
                r"(?:send|give)\s+me)|with|for|spaced)"
                rf"(?=[\s,;.]*{CUT})")
UNTIL_DONE_TIMES = 100
DEFAULT_NAG = (15, 4)           # what a reminder gets when nothing is said
_EVERY_ORDINAL = _rx(r"\b(?:every|each)\s+(\d{1,2})(?:st|nd|rd|th)"
                     r"(?:\s+of\s+(?:the|every|each)\s+month)?\b(?!\s+(?:of\s+)?[a-z]*day)")
_EVERY_UNIT = _rx(rf"\b(?:every|each|once\s+an?)\s+(?:(\d{{1,3}}|other|two|three|four|five|six)\s+)?"
                  rf"(day|week|month|year)s?\b(?:\s+on\s+({_DAY_LIST})\b)?")
_EVERY_WEEKDAY = _rx(r"\b(?:every\s+|each\s+|on\s+)?weekdays\b|\b(?:every|each)\s+(?:weekday|workday)\b")
_EVERY_WEEKEND = _rx(r"\b(?:every|each)\s+weekend\b|\b(?:on\s+)?weekends\b")
_EVERY_DAYS = _rx(rf"\b(?:every|each)\s+(other\s+)?({_DAY_LIST})\b")
_PLURAL_DAYS = _rx(r"\b(?:on\s+)?((?:mon|tues|wednes|thurs|fri|satur|sun)days"
                   r"(?:\s*(?:,|&|/|\band\b|,\s*and\b)\s*(?:mon|tues|wednes|thurs|fri|satur|sun)days)*)\b")
_EVERY_PART = _rx(r"\b(?:every|each)\s+(morning|afternoon|evening|night)\b|\b(nightly)\b")
# Bare adverbs double as adjectives ("send the monthly report"), so they only
# count at the edge of the sentence or beside another time phrase.
_ADVERB = _rx(rf"\b(daily|weekly|monthly|yearly|annually)\b(?=\s*(?:$|[.,!]|{CUT}))")
_ADVERB_FREQ = {"daily": "DAILY", "weekly": "WEEKLY", "monthly": "MONTHLY",
                "yearly": "YEARLY", "annually": "YEARLY"}

_UNIT = r"(m|mins?|minutes?|h|hrs?|hours?|d|days?|w|wks?|weeks?|months?|years?)"
_HALF_HOUR = _rx(r"\bin\s+(?:a\s+)?half\s+(?:an\s+)?hour\b")
_HOUR_AND_HALF = _rx(r"\bin\s+an\s+hour\s+and\s+a\s+half\b")
_IN_COMPOUND = _rx(r"\bin\s+(\d{1,2})\s*h(?:(?:ou)?rs?)?\s*(?:and\s+)?(\d{1,2})\s*m(?:in(?:ute)?s?)?\b")
_IN = _rx(rf"\bin\s+({_COUNT})\s*{_UNIT}\b")
_FROM_NOW = _rx(rf"\b({_COUNT})\s*{_UNIT}\s+from\s+now\b")
_TRAILING_DURATION = _rx(r"(?<!for )(?<!for a )\b(\d{1,3})\s*(m|mins?|minutes?|h|hrs?|hours?)\s*$")

_ISO_DATE = _rx(r"\b(?:on\s+)?(\d{4})-(\d{2})-(\d{2})(?:[t\s]+(?=\d{2}:\d{2}))?")
_TODAY = _rx(r"\b(?:today|tonight|this\s+(morning|afternoon|evening))\b")
_TOMORROW = _rx(r"\b(?:tomorrow|tomorow|tommorow|tommorrow|tmrw|tmr|tmw)\b")
_NEXT_UNIT = _rx(r"\bnext\s+(week|month|year)\b")
_WEEKEND = _rx(r"\b(?:(?:on|over|this|next)\s+)?(?:the\s+)?weekend\b")
_WEEKDAY_LONG = _rx(rf"\b(?:(?:on|by)\s+)?(?:(next|this)\s+)?"
                    r"(monday|tuesday|wednesday|thursday|friday|saturday|sunday)\b")
# "sat", "sun", "wed" are also words; require a clue that a day is meant.
_WEEKDAY_SHORT = _rx(rf"\b(?:on\s+(?:(next|this)\s+)?|(next|this)\s+)({_DAY_SHORT})\b"
                     rf"|\b({_DAY_SHORT})\b(?=\s*(?:at\s+)?(?:\d|noon|morning|afternoon|evening|night|{CUT}))"
                     r"|\b(mon|tues?|weds?|thurs?|thu|fri)\s*$")
_MONTH_DAY = _rx(rf"\b(?:(?:on|by)\s+)?({_MONTH})\.?\s+(?:the\s+)?(\d{{1,2}})(?:st|nd|rd|th)?\b"
                 r"(?!\s*(?::|am\b|pm\b))(?:,?\s+(\d{4})\b)?")
_DAY_MONTH = _rx(rf"\b(?:(?:on|by)\s+)?(?:the\s+)?(\d{{1,2}})(?:st|nd|rd|th)?\s+(?:of\s+)?({_MONTH})\b"
                 r"(?:,?\s+(\d{4})\b)?")
_SLASH = _rx(r"\b(?:on\s+)?(\d{1,2})/(\d{1,2})(?:/(\d{4}|\d{2}))?\b")
_ORDINAL = _rx(r"\b(?:on\s+the|by\s+the|on|the)\s+(\d{1,2})(?:st|nd|rd|th)\b"
               rf"(?=\s*(?:$|[.,!]|at\b|of\b|{CUT}|\d))(?:\s+of\s+(?:the|every|each|next|this)\s+month)?")

_TIME_AMPM = _rx(r"(?:(?:\b(?:at|by|around)\s+|@\s*)|\b)(\d{1,2})(?:[:.](\d{2}))?\s*([ap])\.?m?\b\.?")
_TIME_24 = _rx(r"(?:(?:\b(?:at|by|around)\s+|@\s*)|\b)(\d{1,2}):(\d{2})(?::\d{2})?\b")
_TIME_AT = _rx(r"(?:\bat\s+|@\s*)(\d{1,2})(?:\s*o'?clock)?\b(?!\s*[%/:$-])")
_TIME_WORD = _rx(r"\b(?:at\s+|around\s+)?(noon|midnight|lunchtime)\b|\bat\s+(lunch|night)\b")
_PART = _rx(rf"(?:(?<={CUT})\s*|\b(?:in\s+the|at)\s+)(?:in\s+the\s+)?(morning|afternoon|evening|night)\b")


@dataclass(frozen=True)
class Quick:
    title: str
    due_at: datetime            # naive UTC, like everything stored
    recurrence: str | None
    recur_from: str
    assumed: bool               # no time or date was given; we picked one
    has_when: bool              # any date, time or repeat phrase was recognised
    nag_min: int | None = None      # minutes between asks, when the sentence says
    nag_times: int | None = None    # how many asks in all, then stop


class _Text:
    """The sentence, with recognised phrases cut out as they are found."""

    def __init__(self, text: str):
        self.text = text

    def take(self, pattern: re.Pattern, *, valid=None) -> re.Match | None:
        """Cut out and return the last valid match. The last, because people
        put the time at the end: "buy dec 25 gifts tomorrow"."""
        found = [m for m in pattern.finditer(self.text) if valid is None or valid(m)]
        if not found:
            return None
        match = found[-1]
        self.text = f"{self.text[:match.start()]}{CUT}{self.text[match.end():]}"
        return match


def _count(raw: str | None) -> int:
    if not raw:
        return 1
    raw = re.sub(r"\s+", " ", raw.lower())
    return int(raw) if raw.isdigit() else _COUNT_WORDS[raw]


def _codes(day_list: str) -> list[str]:
    codes = {m[:2].upper() for m in re.findall(_DAY, day_list, re.IGNORECASE)}
    return [code for code in WEEKDAY_CODES if code in codes]


def _rule(freq: str, interval: int = 1, days: list[str] | None = None) -> str:
    rule = f"FREQ={freq}"
    if interval > 1:
        rule += f";INTERVAL={interval}"
    if days:
        rule += f";BYDAY={','.join(days)}"
    return rule


def _take_nag(s: _Text) -> tuple[int | None, int | None]:
    """"8 reminders every 10 minutes then stop" -> (10, 8)."""
    gap = s.take(_GAP)
    if gap is None:
        return None, None
    if s.take(_UNTIL_DONE):
        times = UNTIL_DONE_TIMES
    elif m := s.take(_NAG_TIMES):
        times = _count(m[1]) if m[1] else 2
    else:
        raise InvalidRecurrence(_TOO_OFTEN_MESSAGE)

    # Whichever branch of _GAP matched, its groups are (count, unit).
    found = [g for g in gap.groups() if g]
    unit = found[-1].lower() if found else "hour"       # only "hourly" has none
    raw = found[0].lower() if len(found) > 1 else None
    size = 60 if unit.startswith("h") else 1
    if raw and raw.startswith("half"):
        every = size // 2
    else:
        every = _count(raw) * size
    if not 1 <= every <= 1440:
        raise InvalidRecurrence("Reminders can be from 1 minute to 24 hours apart.")
    if not 1 <= times <= UNTIL_DONE_TIMES:
        raise InvalidRecurrence(f"I can send from 1 to {UNTIL_DONE_TIMES} reminders.")

    s.text = _THEN_STOP.sub(CUT, s.text)
    s.text = _NAG_GLUE.sub(CUT, s.text)
    return every, times


def describe_nag(every: int, times: int) -> str:
    """(10, 8) -> "8 reminders, 10 min apart"."""
    hours, rest = divmod(every, 60)
    gap = f"{hours} h" if hours and not rest else f"{every} min"
    if times == 1:
        return "reminds once"
    if times >= UNTIL_DONE_TIMES:
        return f"every {gap} until done"
    return f"{times} reminders, {gap} apart"


def _take_recurrence(s: _Text) -> tuple[str | None, str | None, int | None]:
    """-> (rule, part of day, day of month)."""
    if s.take(_TOO_OFTEN):
        raise InvalidRecurrence(_TOO_OFTEN_MESSAGE)
    if m := s.take(_EVERY_ORDINAL, valid=lambda m: 1 <= int(m[1]) <= 31):
        return _rule("MONTHLY"), None, int(m[1])
    if s.take(_EVERY_WEEKDAY):
        return _rule("WEEKLY", days=list(WEEKDAY_CODES[:5])), None, None
    if s.take(_EVERY_WEEKEND):
        return _rule("WEEKLY", days=["SA", "SU"]), None, None
    if m := s.take(_EVERY_UNIT, valid=lambda m: m[1] != "0"):
        freq = _FREQ[m[2].lower()]
        days = _codes(m[3]) if m[3] and freq == "WEEKLY" else None
        return _rule(freq, _count(m[1]), days), None, None
    if m := s.take(_EVERY_PART):
        return _rule("DAILY"), (m[1] or "night").lower(), None
    if m := s.take(_EVERY_DAYS):
        return _rule("WEEKLY", 2 if m[1] else 1, _codes(m[2])), None, None
    if m := s.take(_PLURAL_DAYS):
        return _rule("WEEKLY", days=_codes(m[1])), None, None
    return None, None, None


def _take_relative(s: _Text, local_now: datetime, rule: str | None) -> tuple[datetime | None, bool]:
    """-> ("in 20 minutes" as a wall time, whether it fixes the time of day)."""
    if s.take(_HOUR_AND_HALF):
        return local_now + timedelta(minutes=90), True
    if s.take(_HALF_HOUR):
        return local_now + timedelta(minutes=30), True
    if m := s.take(_IN_COMPOUND):
        return local_now + timedelta(hours=int(m[1]), minutes=int(m[2])), True
    m = s.take(_FROM_NOW) or s.take(_IN)
    if m is None and rule is None:
        m = s.take(_TRAILING_DURATION)
    if m is None:
        return None, False
    n, unit = _count(m[1]), m[2].lower()
    if unit.startswith("mo"):
        return local_now + relativedelta(months=n), False
    key = {"m": "minutes", "h": "hours", "d": "days", "w": "weeks", "y": "years"}[unit[0]]
    return local_now + relativedelta(**{key: n}), unit[0] in "mh"


def _date(year: int, month: int, day: int) -> datetime | None:
    try:
        return datetime(year, month, day)
    except ValueError:
        return None


def _upcoming(month: int, day: int, year: str | None, today: datetime) -> datetime | None:
    if year:
        return _date(int(year) + (2000 if len(year) == 2 else 0), month, day)
    # Up to eight years covers Feb 29 across a skipped century leap year.
    for offset in range(9):
        found = _date(today.year + offset, month, day)
        if found and found >= today:
            return found
    return None


def _month_number(name: str) -> int:
    return _MONTHS.index(name[:3].lower()) + 1


def _upcoming_day_of_month(day: int, today: datetime) -> datetime:
    month = today.replace(day=1)
    while True:
        found = _date(month.year, month.month, day)
        if found and found >= today:
            return found
        month += relativedelta(months=1)


def _take_date(s: _Text, today: datetime) -> tuple[datetime | None, str | None]:
    """-> (midnight of the day named, part of day implied by the phrase)."""
    if m := s.take(_ISO_DATE, valid=lambda m: _date(int(m[1]), int(m[2]), int(m[3]))):
        return _date(int(m[1]), int(m[2]), int(m[3])), None
    if s.take(_TOMORROW):
        return today + timedelta(days=1), None
    if m := s.take(_TODAY):
        return today, "tonight" if m[0].lower() == "tonight" else (m[1] or "").lower() or None
    if m := s.take(_MONTH_DAY, valid=lambda m: _upcoming(_month_number(m[1]), int(m[2]), m[3], today)):
        return _upcoming(_month_number(m[1]), int(m[2]), m[3], today), None
    if m := s.take(_DAY_MONTH, valid=lambda m: _upcoming(_month_number(m[2]), int(m[1]), m[3], today)):
        return _upcoming(_month_number(m[2]), int(m[1]), m[3], today), None
    if m := s.take(_SLASH, valid=lambda m: _upcoming(int(m[1]), int(m[2]), m[3], today)
                   if 1 <= int(m[1]) <= 12 else None):
        return _upcoming(int(m[1]), int(m[2]), m[3], today), None
    if m := s.take(_ORDINAL, valid=lambda m: 1 <= int(m[1]) <= 31):
        return _upcoming_day_of_month(int(m[1]), today), None
    if m := s.take(_WEEKDAY_LONG) or s.take(_WEEKDAY_SHORT):
        name = next(g for g in reversed(m.groups()) if g and g.lower() not in ("next", "this"))
        ahead = (WEEKDAY_CODES.index(name[:2].upper()) - today.weekday()) % 7
        # Naming today's own weekday means the next one.
        return today + timedelta(days=ahead or 7), None
    if s.take(_WEEKEND):
        return today + timedelta(days=(5 - today.weekday()) % 7 or 7), None
    if m := s.take(_NEXT_UNIT):
        return today + relativedelta(**{f"{m[1].lower()}s": 1}), None
    return None, None


def _take_time(s: _Text) -> tuple[int, int, bool] | None:
    """-> (hour, minute, whether am/pm is still unknown)."""
    if m := s.take(_TIME_AMPM, valid=lambda m: 1 <= int(m[1]) <= 12 and int(m[2] or 0) < 60):
        return int(m[1]) % 12 + (12 if m[3].lower() == "p" else 0), int(m[2] or 0), False
    if m := s.take(_TIME_24, valid=lambda m: int(m[1]) < 24 and int(m[2]) < 60):
        hour = int(m[1])
        return hour, int(m[2]), 1 <= hour <= 12 and not m[1].startswith("0")
    if m := s.take(_TIME_AT, valid=lambda m: int(m[1]) < 24):
        hour = int(m[1])
        return hour, 0, 1 <= hour <= 12
    if m := s.take(_TIME_WORD):
        return PARTS_OF_DAY[(m[1] or m[2]).lower()], 0, False
    return None


def _settle_hour(hour: int, minute: int, part: str | None, local_now: datetime,
                 *, is_today: bool) -> int:
    """Pick am or pm for a bare "at 6" the way a person would."""
    if part in ("morning",):
        return hour % 12
    if part in ("afternoon", "evening", "night", "tonight"):
        return hour % 12 + 12
    if hour == 12:
        return 12
    guess = hour + 12 if hour < 7 else hour
    if is_today and (guess, minute) <= (local_now.hour, local_now.minute) and guess < 12:
        return guess + 12
    return guess


def _clean_title(text: str) -> str:
    title = re.sub(rf"[\s{CUT}]*{CUT}[\s{CUT}]*", " ", text)
    title = _LEAD.sub("", title)
    title = _FILLER.sub("", title.strip())
    title = re.sub(r"\s+([,.!?])", r"\1", re.sub(r"\s+", " ", title))
    title = re.sub(r"(?:\s+(?:on|at|by|in|and|starting|from))+$", "", title.strip(" ,;:-"),
                   flags=re.IGNORECASE)
    title = title.strip(" ,;:-")
    return title[:1].upper() + title[1:]


def parse_quick(text: str, *, tz: str, now: datetime | None = None) -> Quick:
    """Read a whole sentence. Raises only for a repeat we cannot honour."""
    now = now or utcnow()
    local_now = to_local_naive(now, tz).replace(second=0, microsecond=0)
    today = local_now.replace(hour=0, minute=0)
    s = _Text(re.sub(r"\s+", " ", text.replace(CUT, "").replace("’", "'")).strip())

    after_done = s.take(_AFTER_DONE) is not None
    # Before the repeat rules, which refuse anything more often than daily.
    nag_min, nag_times = _take_nag(s)
    rule, part, month_day = _take_recurrence(s)
    relative, exact = _take_relative(s, local_now, rule)
    day, day_part = (None, None) if relative else _take_date(s, today)
    clock = None if exact else _take_time(s)
    if not exact and (m := s.take(_PART)):
        part = m[1].lower()
    part = part or day_part
    if rule is None and (m := s.take(_ADVERB)):
        rule = _rule(_ADVERB_FREQ[m[1].lower()])
    if month_day:
        day = _upcoming_day_of_month(month_day, today)

    has_when = any((rule, relative, day, clock, part))
    recur_from = "completion" if after_done and rule and "BYDAY" not in rule else "schedule"
    title = _clean_title(s.text)

    def result(local_due: datetime) -> Quick:
        return Quick(title=title, due_at=from_local_naive(local_due, tz), recurrence=rule,
                     recur_from=recur_from, assumed=not has_when, has_when=has_when,
                     nag_min=nag_min, nag_times=nag_times)

    if exact or not has_when:
        return result(relative or local_now + timedelta(hours=1))

    start = (relative or day or today).replace(hour=0, minute=0)
    if clock:
        hour, minute, ambiguous = clock
        if ambiguous:
            hour = _settle_hour(hour, minute, part, local_now,
                                is_today=start == today and rule is None)
    elif part:
        hour, minute = PARTS_OF_DAY[part], 0
    else:
        hour, minute = DEFAULT_HOUR, 0
        if rule is None and start == today:
            # "call mom today": soon, not this morning at nine.
            return result(local_now + timedelta(hours=1))
    due = start.replace(hour=hour, minute=minute)

    if rule:
        if "BYDAY" in rule:
            # Align the first firing with a listed day. INTERVAL only matters
            # between firings, so it is left out of this search.
            days = rule.split("BYDAY=")[1]
            due = rrulestr(f"FREQ=WEEKLY;BYDAY={days}", dtstart=due).after(
                max(due - timedelta(minutes=1), local_now), inc=False)
        elif due <= local_now:
            if day is None:
                due += timedelta(days=1)
            else:
                due = rrulestr(rule, dtstart=due).after(local_now, inc=False)
    elif due <= local_now and (day is None or day == today):
        due += timedelta(days=1)
    return result(due)


def parse_when_phrase(text: str, *, tz: str, now: datetime) -> datetime | None:
    """A phrase that is *only* a time ("friday at 6"), or None if it is not."""
    try:
        quick = parse_quick(text, tz=tz, now=now)
    except (InvalidRecurrence, InvalidTime):
        return None
    if quick.title or quick.recurrence or quick.nag_times or not quick.has_when:
        return None
    return quick.due_at


_NOUN = {"DAILY": "day", "WEEKLY": "week", "MONTHLY": "month", "YEARLY": "year"}
_DAY_NAME = dict(zip(WEEKDAY_CODES, ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")))


def describe_repeat(rule: str | None) -> str:
    """"FREQ=WEEKLY;BYDAY=TU" -> "every Tue"."""
    if not rule:
        return ""
    parts = dict(chunk.split("=", 1) for chunk in rule.upper().split(";") if "=" in chunk)
    noun = _NOUN.get(parts.get("FREQ", ""))
    if noun is None:
        return rule
    interval = int(parts.get("INTERVAL", 1))
    every = {1: f"every {noun}", 2: f"every other {noun}"}.get(interval, f"every {interval} {noun}s")
    if "BYDAY" not in parts:
        return every
    days = set(parts["BYDAY"].split(","))
    if days == set(WEEKDAY_CODES[:5]):
        names = "weekday"
    elif days == {"SA", "SU"}:
        names = "weekend day"
    else:
        names = ", ".join(_DAY_NAME[c] for c in WEEKDAY_CODES if c in days)
    return f"every {names}" if interval == 1 else f"{every} on {names}"


def describe_when(due_at: datetime, *, tz: str, now: datetime | None = None) -> str:
    """"today 7:00 PM", "tomorrow 9:00 AM", "Fri, Jan 8 at 6:00 PM"."""
    local = to_local_naive(due_at, tz)
    today = to_local_naive(now or utcnow(), tz).date()
    clock = f"{local:%I:%M %p}".lstrip("0")
    days = (local.date() - today).days
    if days in (-1, 0, 1):
        return f"{('yesterday', 'today', 'tomorrow')[days + 1]} {clock}"
    year = f", {local.year}" if local.year != today.year and days > 180 else ""
    return f"{local:%a, %b} {local.day}{year} at {clock}"
