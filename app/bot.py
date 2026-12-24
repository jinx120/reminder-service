import logging
import re
from functools import partial

from sqlmodel import select
from telegram import InlineKeyboardButton, InlineKeyboardMarkup
from telegram.ext import (
    Application,
    CallbackQueryHandler,
    CommandHandler,
    MessageHandler,
    filters,
)

from app.config import Settings
from app.db import Database
from app.errors import ReminderNotFound, ServiceError
from app.models import Notification, Reminder, ReminderStatus
from app.quickadd import (
    DEFAULT_NAG,
    describe_nag,
    describe_repeat,
    describe_when,
    parse_quick,
)
from app.service import (
    ack_reminder,
    delete_reminder,
    find_reply_ack_target,
    get_reminder,
    latest_notification,
    list_reminders,
    quick_add,
    snooze_reminder,
    update_reminder,
)
from app.timeutil import parse_duration_minutes, to_local_naive, utcnow

logger = logging.getLogger("reminder.bot")

# Callback data is "<prefix><reminder id>" or "<prefix><reminder id>:<argument>".
CALLBACK_PREFIX = "ack:"
SNOOZE_PREFIX = "snooze:"
WHEN_PREFIX = "when:"
REPEAT_PREFIX = "repeat:"
UNDO_PREFIX = "undo:"
MEANT_DONE_PREFIX = "meant:"
PREFIXES = (CALLBACK_PREFIX, SNOOZE_PREFIX, WHEN_PREFIX, REPEAT_PREFIX,
            UNDO_PREFIX, MEANT_DONE_PREFIX)

HELP = (
    "Just tell me what and when:\n\n"
    "• take the bins out every tuesday at 7pm\n"
    "• call mom tomorrow at 9\n"
    "• check the oven in 20 minutes\n"
    "• turn in phone tomorrow at 3pm, 8 reminders 10 minutes apart\n\n"
    "When I remind you, tap a button, say “done”, or say when to "
    "ask again (“2h”, “tomorrow”).\n\n"
    "/list shows what's coming up."
)

_DONE = re.compile(
    r"^(?:thanks|thank\s+you|"
    r"(?:(?:ok(?:ay)?|k|yes|yep|yeah|yup)[\s,.!]*)?"
    r"(?:(?:i(?:'ve|\s+have)?\s+)?(?:all\s+)?(?:already\s+)?"
    r"(?:done|did(?:\s+(?:it|that))?|finished|complete[d]?|handled|sorted|ack))?"
    r"(?:\s+(?:it|that|already|now|thanks|thank\s+you))*)[\s.!✅👍]*$",
    re.IGNORECASE,
)
_LATER = re.compile(r"^(?:snooze|later|not\s+(?:now|yet))[\s.!]*(.*)$", re.IGNORECASE)


def _button(label: str, data: str) -> InlineKeyboardButton:
    return InlineKeyboardButton(label, callback_data=data)


def _compose(reminder: Reminder, tz: str) -> str:
    """Plain-text message body. No parse_mode, so titles never need escaping."""
    lines = [f"⏰ {reminder.title}"]
    if reminder.note:
        lines.append(reminder.note)
    footer = describe_when(reminder.due_at, tz=tz)
    if reminder.recurrence:
        footer += f" · 🔁 {describe_repeat(reminder.recurrence)}"
    if reminder.retry_count:
        footer += f" · nudge {reminder.retry_count + 1}/{reminder.max_retries}"
    lines.append(footer[:1].upper() + footer[1:])
    return "\n\n".join(lines)


async def send_reminder_message(
    bot, chat_id: int, reminder: Reminder, *, tz: str = "UTC", snooze_min: int = 15
) -> int:
    """Send one nag with Done and Snooze buttons. Returns the message id."""
    snooze = f"{SNOOZE_PREFIX}{reminder.id}"
    keyboard = InlineKeyboardMarkup([
        [_button("✅ Done", f"{CALLBACK_PREFIX}{reminder.id}")],
        [
            _button(f"💤 {snooze_min} min", snooze),
            _button("1 hour", f"{snooze}:1h"),
            _button("Tomorrow", f"{snooze}:tomorrow"),
        ],
    ])
    message = await bot.send_message(
        chat_id=chat_id,
        text=_compose(reminder, tz),
        reply_markup=keyboard,
    )
    return message.message_id


def _added(reminder: Reminder, tz: str, *, assumed: bool = False) -> str:
    text = f"👍 {reminder.title}\n\n{describe_when(reminder.due_at, tz=tz)}"
    if reminder.recurrence:
        text += f" · 🔁 {describe_repeat(reminder.recurrence)}"
    if (reminder.retry_interval_min, reminder.max_retries) != DEFAULT_NAG:
        text += f" · 🔔 {describe_nag(reminder.retry_interval_min, reminder.max_retries)}"
    if assumed:
        text += "\n\nYou didn't say when, so I picked an hour from now. Change it below."
    return text


def _adjust_keyboard(reminder: Reminder, *, done_target: Reminder | None = None):
    """One tap to fix whatever was misread."""
    when, repeat = f"{WHEN_PREFIX}{reminder.id}", f"{REPEAT_PREFIX}{reminder.id}"
    rows = []
    if done_target is not None:
        rows.append([_button(f"✅ I meant “{done_target.title[:30]}” is done",
                             f"{MEANT_DONE_PREFIX}{reminder.id}:{done_target.id}")])
    rows.append([
        _button("1 hour", f"{when}:in 1 hour"),
        _button("Tonight", f"{when}:tonight"),
        _button("Tomorrow", f"{when}:tomorrow"),
    ])
    if reminder.recurrence:
        rows.append([_button("Don't repeat", f"{repeat}:"),
                     _button("🗑 Undo", f"{UNDO_PREFIX}{reminder.id}")])
    else:
        rows.append([_button("🔁 Daily", f"{repeat}:FREQ=DAILY"),
                     _button("🔁 Weekly", f"{repeat}:FREQ=WEEKLY"),
                     _button("🗑 Undo", f"{UNDO_PREFIX}{reminder.id}")])
    return InlineKeyboardMarkup(rows)


async def handle_callback(update, context, *, db: Database, settings: Settings) -> None:
    """Any inline button tap."""
    query = update.callback_query
    if query.message.chat_id != settings.chat_id:
        logger.warning("ignoring callback from unauthorised chat %s", query.message.chat_id)
        await query.answer("Not authorised.")
        return

    await query.answer()
    data = query.data or ""
    prefix = next((p for p in PREFIXES if data.startswith(p)), None)
    if prefix is None:
        return
    raw_id, _, argument = data[len(prefix):].partition(":")
    try:
        reminder_id = int(raw_id)
    except ValueError:
        return

    now, tz = utcnow(), settings.timezone
    original = query.message.text or ""

    if prefix == CALLBACK_PREFIX:
        with db.session() as session:
            acked = ack_reminder(session, reminder_id, now=now, tz=tz)
            suffix = _done_text(session, reminder_id, now, tz) if acked else "(already resolved)"
        # Passing no reply_markup drops the buttons, so the message cannot be re-tapped.
        await query.edit_message_text(text=f"{original}\n\n{suffix}")
        return

    if prefix == UNDO_PREFIX:
        with db.session() as session:
            try:
                delete_reminder(session, reminder_id)
            except ReminderNotFound:
                pass
        await query.edit_message_text(text="🗑 Removed.")
        return

    if prefix == MEANT_DONE_PREFIX:
        with db.session() as session:
            try:
                target = get_reminder(session, int(argument))
                title = target.title
                ack_reminder(session, target.id, now=now, tz=tz)
                delete_reminder(session, reminder_id)
            except (ReminderNotFound, ValueError):
                await query.edit_message_text(text="That one is already gone.")
                return
        await query.edit_message_text(text=f"✅ Marked “{title}” done.")
        return

    try:
        with db.session() as session:
            if prefix == SNOOZE_PREFIX:
                reminder = _snooze(session, reminder_id, argument or None, settings, now)
                await query.edit_message_text(
                    text=f"{original}\n\n💤 Snoozed until {describe_when(reminder.due_at, tz=tz)}"
                )
                return
            changes = ({"due_at": argument} if prefix == WHEN_PREFIX
                       else {"recurrence": argument or None, "recur_from": "schedule"})
            reminder = update_reminder(session, reminder_id, changes, tz=tz, now=now)
            await query.edit_message_text(
                text=_added(reminder, tz), reply_markup=_adjust_keyboard(reminder)
            )
    except ServiceError as exc:
        # A cap or a stale button is normal user behaviour, not a bug.
        await query.edit_message_text(text=f"{original}\n\n{exc}")


def _snooze(session, reminder_id: int, duration: str | None, settings: Settings, now):
    return snooze_reminder(
        session,
        reminder_id,
        duration=duration,
        default_minutes=settings.default_snooze_min,
        max_snoozes=settings.max_snoozes,
        tz=settings.timezone,
        now=now,
    )


def _done_text(session, reminder_id: int, now, tz: str) -> str:
    text = f"✅ Done at {to_local_naive(now, tz):%H:%M}"
    reminder = get_reminder(session, reminder_id)
    if reminder.status == ReminderStatus.pending.value:
        text += f" · next {describe_when(reminder.due_at, tz=tz)}"
    return text


def _replied_to(session, message) -> Reminder | None:
    """The reminder whose nag this message is a Telegram reply to, if any."""
    replied = getattr(message, "reply_to_message", None)
    if replied is None:
        return None
    notification = session.exec(
        select(Notification).where(Notification.telegram_message_id == replied.message_id)
    ).first()
    reminder = session.get(Reminder, notification.reminder_id) if notification else None
    return reminder if reminder and reminder.status == ReminderStatus.pending.value else None


async def handle_text(update, context, *, db: Database, settings: Settings) -> None:
    """Plain text: "done", a time to snooze until, or a new reminder."""
    if update.effective_chat.id != settings.chat_id:
        logger.warning("ignoring message from unauthorised chat %s", update.effective_chat.id)
        return

    text = update.message.text.strip().replace("’", "'")
    now, tz = utcnow(), settings.timezone
    reply = update.message.reply_text

    with db.session() as session:
        replied = _replied_to(session, update.message)
        target = replied or find_reply_ack_target(session)

        if _DONE.match(text):
            if target is None:
                await reply("Nothing pending.")
                return
            await _ack_by_text(session, target, reply, context, settings, now)
            return

        try:
            later = _LATER.match(text)
            # "later buy milk" is a new reminder, not a snooze.
            wanted = (later[1] if later else text).strip()
            is_time = parse_duration_minutes(wanted) is not None
            if not is_time:
                parsed = parse_quick(wanted, tz=tz, now=now)
                # "8 times, 10 minutes apart" on its own is not a time to snooze to.
                is_time = not parsed.title and parsed.nag_times is None
            if is_time:
                if target is None:
                    await reply("What should I remind you about? "
                                "For example: “call mom tomorrow at 9”.")
                    return
                snoozed = _snooze(session, target.id, wanted or None, settings, now)
                await reply(f"💤 “{snoozed.title}” again {describe_when(snoozed.due_at, tz=tz)}.")
                return

            if replied is not None:
                # Any other words sent as a direct reply to a nag mean "dealt with".
                await _ack_by_text(session, replied, reply, context, settings, now)
                return

            reminder, quick = quick_add(
                session,
                text,
                retry_interval_min=settings.default_retry_interval_min,
                max_retries=settings.default_max_retries,
                tz=tz,
                now=now,
            )
        except ServiceError as exc:
            await reply(str(exc))
            return

        await reply(
            _added(reminder, tz, assumed=quick.assumed),
            reply_markup=_adjust_keyboard(
                reminder, done_target=target if quick.assumed else None
            ),
        )


async def _ack_by_text(session, target: Reminder, reply, context, settings, now) -> None:
    title, tz = target.title, settings.timezone
    notification = latest_notification(session, target.id)
    message_id = notification.telegram_message_id if notification else None
    ack_reminder(session, target.id, now=now, tz=tz)
    done = _done_text(session, target.id, now, tz)

    await reply(f"✅ Marked “{title}” done.")
    if message_id is None:
        return
    try:
        await context.bot.edit_message_text(
            chat_id=settings.chat_id, message_id=message_id, text=f"⏰ {title}\n\n{done}"
        )
    except Exception:
        # The original may be too old to edit; the ack itself already stuck.
        logger.info("could not edit message %s for reminder ack", message_id)


async def handle_help(update, context) -> None:
    await update.message.reply_text(HELP)


async def handle_list(update, context, *, db: Database, settings: Settings) -> None:
    with db.session() as session:
        pending = list_reminders(session, status=ReminderStatus.pending.value)
        lines = [
            f"• {r.title} — {describe_when(r.due_at, tz=settings.timezone)}"
            + (f" 🔁 {describe_repeat(r.recurrence)}" if r.recurrence else "")
            for r in sorted(pending, key=lambda r: r.due_at)[:30]
        ]
    await update.message.reply_text("\n".join(lines) or "Nothing coming up.")


def build_application(settings: Settings, db: Database) -> Application:
    """Wire the long-polling Telegram application.

    The chat filter is a second guard in front of the per-handler check, so an
    unauthorised chat is dropped before any handler body runs.
    """
    application = Application.builder().token(settings.bot_token).build()
    mine = filters.Chat(chat_id=settings.chat_id)
    bound = {"db": db, "settings": settings}
    application.add_handler(CallbackQueryHandler(partial(handle_callback, **bound)))
    application.add_handler(CommandHandler(["start", "help"], handle_help, filters=mine))
    application.add_handler(CommandHandler("list", partial(handle_list, **bound), filters=mine))
    application.add_handler(
        MessageHandler(filters.TEXT & ~filters.COMMAND & mine, partial(handle_text, **bound))
    )
    return application
