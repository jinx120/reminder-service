from datetime import datetime

import pytest

from app.errors import InvalidRecurrence
from app.quickadd import describe_repeat, describe_when, parse_quick

TZ = "America/Los_Angeles"
# Thursday 17 Dec 2026, 10:00 in Los Angeles.
NOW = datetime(2026, 12, 17, 18, 0)


def local(text, now=NOW):
    from app.timeutil import to_local_naive
    q = parse_quick(text, tz=TZ, now=now)
    return q.title, f"{to_local_naive(q.due_at, TZ):%m-%d %H:%M}", q.recurrence


@pytest.mark.parametrize("text,title,due,rule", [
    ("take the bins out every tuesday at 7pm", "Take the bins out", "12-22 19:00", "FREQ=WEEKLY;BYDAY=TU"),
    ("remind me to call mom tomorrow at 9", "Call mom", "12-18 09:00", None),
    ("Remind me in 20 minutes to check the oven", "Check the oven", "12-17 10:20", None),
    ("pizza 10 min", "Pizza", "12-17 10:10", None),
    ("check oven in half an hour", "Check oven", "12-17 10:30", None),
    ("stretch in 1h30m", "Stretch", "12-17 11:30", None),
    ("stretch in a couple of hours", "Stretch", "12-17 12:00", None),
    ("call mom friday at 6", "Call mom", "12-18 18:00", None),
    ("call mom at 3 about the trip", "Call mom about the trip", "12-17 15:00", None),
    ("standup at 9", "Standup", "12-17 21:00", None),
    ("gym tonight", "Gym", "12-17 20:00", None),
    ("gym tonight at 8", "Gym", "12-17 20:00", None),
    ("email sam tomorrow morning", "Email sam", "12-18 09:00", None),
    ("email sam in the morning", "Email sam", "12-18 09:00", None),
    ("dentist dec 28 at 2:30pm", "Dentist", "12-28 14:30", None),
    ("dentist on the 5th", "Dentist", "01-05 09:00", None),
    ("dentist 5/3 at 11am", "Dentist", "05-03 11:00", None),
    ("lunch with jo at noon", "Lunch with jo", "12-17 12:00", None),
    ("meeting 14:00", "Meeting", "12-17 14:00", None),
    ("call bank today", "Call bank", "12-17 11:00", None),
    ("water plants every 3 days", "Water plants", "12-18 09:00", "FREQ=DAILY;INTERVAL=3"),
    ("pills every day at 8am", "Pills", "12-18 08:00", "FREQ=DAILY"),
    ("pills every night", "Pills", "12-17 20:00", "FREQ=DAILY"),
    ("pills twice? no, daily at 9pm", "Pills twice? no", "12-17 21:00", "FREQ=DAILY"),
    ("gym every mon, wed and fri at 6am", "Gym", "12-18 06:00", "FREQ=WEEKLY;BYDAY=MO,WE,FR"),
    ("gym mondays and thursdays at 6pm", "Gym", "12-17 18:00", "FREQ=WEEKLY;BYDAY=MO,TH"),
    ("standup every weekday at 9:30am", "Standup", "12-18 09:30", "FREQ=WEEKLY;BYDAY=MO,TU,WE,TH,FR"),
    ("recycling every other friday", "Recycling", "12-18 09:00", "FREQ=WEEKLY;INTERVAL=2;BYDAY=FR"),
    ("rent every month on the 1st", "Rent", "01-01 09:00", "FREQ=MONTHLY"),
    ("rent every 1st of the month", "Rent", "01-01 09:00", "FREQ=MONTHLY"),
    ("mom's birthday every year on march 5", "Mom's birthday", "03-05 09:00", "FREQ=YEARLY"),
    ("send the monthly report friday", "Send the monthly report", "12-18 09:00", None),
    ("backup weekly", "Backup", "12-18 09:00", "FREQ=WEEKLY"),
    ("buy dec 25 gifts tomorrow", "Buy dec 25 gifts", "12-18 09:00", None),
    ("run for 30 minutes tomorrow", "Run for 30 minutes", "12-18 09:00", None),
    ("buy 6 eggs saturday", "Buy 6 eggs", "12-19 09:00", None),
    ("put the plant in the sun", "Put the plant in the sun", "12-17 11:00", None),
    ("take bins out 7am", "Take bins out", "12-18 07:00", None),
])
def test_everyday_sentences(text, title, due, rule):
    assert local(text) == (title, due, rule)


def test_no_time_is_filled_in_and_flagged():
    quick = parse_quick("buy milk", tz=TZ, now=NOW)
    assert quick.assumed and quick.title == "Buy milk"
    assert quick.due_at == datetime(2026, 12, 17, 19, 0)


def test_repeat_counted_from_completion():
    quick = parse_quick("change filter every 3 months after i finish", tz=TZ, now=NOW)
    assert (quick.title, quick.recur_from) == ("Change filter", "completion")


def test_a_pure_time_has_no_title():
    assert parse_quick("tomorrow at 9", tz=TZ, now=NOW).title == ""


def test_hourly_repeat_is_refused_plainly():
    with pytest.raises(InvalidRecurrence, match="every day"):
        parse_quick("drink water every 2 hours", tz=TZ, now=NOW)


@pytest.mark.parametrize("text", [
    "dinner 99/99", "x 31 feb", "x every 45th", "\x00", "", "at", "every", "in", "feb 30 thing"])
def test_odd_input_never_crashes(text):
    parse_quick(text, tz=TZ, now=NOW)


@pytest.mark.parametrize("rule,text", [
    ("FREQ=WEEKLY;BYDAY=TU", "every Tue"), ("FREQ=DAILY", "every day"),
    ("FREQ=WEEKLY;BYDAY=MO,TU,WE,TH,FR", "every weekday"),
    ("FREQ=DAILY;INTERVAL=3", "every 3 days"), (None, ""),
    ("FREQ=WEEKLY;INTERVAL=2;BYDAY=FR", "every other week on Fri"),
])
def test_describe_repeat(rule, text):
    assert describe_repeat(rule) == text


def test_describe_when():
    assert describe_when(datetime(2026, 12, 18, 3, 0), tz=TZ, now=NOW) == "today 7:00 PM"
    assert describe_when(datetime(2026, 12, 18, 17, 0), tz=TZ, now=NOW) == "tomorrow 9:00 AM"
    assert describe_when(datetime(2026, 12, 23, 3, 0), tz=TZ, now=NOW) == "Tue, Dec 22 at 7:00 PM"
