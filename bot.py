"""Run one polling worker per bot token."""

import asyncio
import logging
import os
import secrets
import time
from contextlib import suppress
from pathlib import Path
from urllib.parse import quote

from aiogram import Bot, Dispatcher
from aiogram.exceptions import (
    TelegramAPIError,
    TelegramBadRequest,
    TelegramForbiddenError,
    TelegramRetryAfter,
)
from aiogram.types import (
    BotCommand,
    CallbackQuery,
    FSInputFile,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    InputMediaPhoto,
    KeyboardButton,
    Message,
    ReplyKeyboardMarkup,
)
from psycopg import Error as DatabaseError
from psycopg_pool import PoolTimeout

from storage import Store

CHANNEL = "https://t.me/DrewFXHub"
DRAFT = "Hello, I want to start my $5,000 signals trading journey."
CONTACT = "https://t.me/drewFxx?text=" + quote(DRAFT, safe="")
INTRO = "You're one click away from exploring Drewfx forex signals for your $5,000 USD trading goal."
QUESTION = "Have you joined @DrewFXHub? Once you’ve joined, you can ask Drewfx about getting started."
PRIVACY = (
    "After /start, Drewfx saves your Telegram ID, name, username, language, interaction times "
    "and progress for the private admin dashboard. We also keep message IDs for cleanup. "
    "We don’t store your chat text or check channel membership. "
    "Use /forget to delete your record and cancel pending steps."
)
PHOTOS = Path(__file__).parent / "images"
LOG = logging.getLogger("drewcopy")


def inline(*rows):
    return InlineKeyboardMarkup(inline_keyboard=[list(row) for row in rows])


def choice(text, data):
    return InlineKeyboardButton(text=text, callback_data=data)


JOIN = inline([InlineKeyboardButton(text="Join Channel", url=CHANNEL)])
CHECK = inline([choice("Yes, I've joined", "yes")], [choice("No, I haven't", "no")])
DM = inline([InlineKeyboardButton(text="Message @drewFxx", url=CONTACT)])
PANEL = ReplyKeyboardMarkup(
    keyboard=[
        [KeyboardButton(text="Users & Stats"), KeyboardButton(text="View Users")],
        [KeyboardButton(text="Preview Flow")],
    ],
    resize_keyboard=True,
    is_persistent=True,
)


def challenge():
    a, b = secrets.randbelow(11) + 5, secrets.randbelow(9) + 1
    total = a + b
    rng = secrets.SystemRandom()
    options = [total, *rng.sample([total + i for i in (-3, -2, -1, 1, 2, 3)], 2)]
    rng.shuffle(options)
    buttons = inline([choice(str(n), f"sum:{n}") for n in options])
    return (
        f"Complete this quick verification to continue.\n\nWhat is {a} + {b}?",
        total,
        buttons,
    )


def photos(folder):
    if not folder.is_dir():
        return []
    files = sorted(
        (
            f
            for f in folder.iterdir()
            if f.is_file()
            and f.suffix.lower() in {".jpg", ".jpeg", ".png"}
            and 0 < f.stat().st_size < 10_000_000
        ),
        key=lambda f: f.name.casefold(),
    )
    return files[:5] if len(files) >= 5 else []


class Flow:
    def __init__(self, bot, store, admin, folder=PHOTOS):
        self.bot, self.db, self.admin, self.folder = bot, store, admin, folder
        self.locks = [asyncio.Lock() for _ in range(512)]

    def lock(self, uid):
        return self.locks[uid % len(self.locks)]

    async def send(self, uid, text, markup=None, private=False):
        msg = await self.bot.send_message(
            uid, text, reply_markup=markup, protect_content=private
        )
        return msg.message_id

    async def dashboard(self, uid, action, page=0):
        if uid != self.admin:
            return
        if action == "stats":
            s = await self.db.stats(uid)
            rate = 100 * s["confirmed"] / max(1, s["total"])
            report = (
                f"Users & Stats\n\nUsers  {s['total']}   ·   Starts  {s['starts']}\n"
                f"New today (UTC)  {s['today']}\nActive in 24 hours  {s['active']}\n\n"
                f"Passed verification  {s['verified']}\nWrong attempts  {s['wrong']}\n"
                f"Requested another link  {s['declined']}\n"
                f"Self-reported joins  {s['confirmed']} ({rate:.1f}% of users)"
            )
            await self.send(uid, report, PANEL, True)
        elif action == "users":
            rows = await self.db.recent(uid, page)
            lines = [f"Users · Page {page + 1} · UTC"]
            for r in rows[:8]:
                name = " ".join(r["full_name"].split())[:60]
                handle = "@" + r["username"] if r["username"] else "no username"
                lines.append(
                    f"{name} · {handle} · {r['lang'] or '—'}\n"
                    f"ID {r['uid']} · Starts {r['starts']} · Yes {r['confirmed']}\n"
                    f"First {r['first_seen']:%Y-%m-%d %H:%M} · Last {r['last_seen']:%Y-%m-%d %H:%M}\n"
                    f"Step · {r['stage']}"
                )
            if not rows:
                lines.append("No users on this page yet.")
            nav = []
            if page:
                nav.append(choice("Previous", f"page:{page - 1}"))
            if len(rows) > 8:
                nav.append(choice("Next", f"page:{page + 1}"))
            await self.send(uid, "\n\n".join(lines), inline(nav) if nav else None, True)
        else:
            await self.send(
                uid,
                "Admin\n\nSelect a report or preview the user flow.\n"
                f"Channel photos ready · {len(photos(self.folder))}/5",
                PANEL,
                True,
            )

    async def message(self, m: Message):
        user = m.from_user
        if m.chat.type != "private" or not user or m.chat.id != user.id:
            return
        uid = user.id
        text = (m.text or "").strip()
        cmd = (
            text.split(" ", 1)[0].split("@", 1)[0].lower()
            if text.startswith("/")
            else text
        )
        async with self.lock(uid):
            if cmd == "/id":
                await self.send(uid, f"Your Telegram ID is {uid}.")
                return
            if cmd == "/privacy":
                await self.send(uid, PRIVACY)
                return
            if cmd == "/forget":
                ids = await self.db.forget(uid)
                for start in range(0, len(ids), 100):
                    with suppress(TelegramAPIError):
                        await self.bot.delete_messages(uid, ids[start : start + 100])
                await self.send(
                    uid,
                    "Your saved bot data has been deleted. Use /start to begin again.",
                )
                return
            if uid == self.admin and cmd not in ("/preview", "Preview Flow"):
                action = {
                    "/stats": "stats",
                    "Users & Stats": "stats",
                    "/users": "users",
                    "View Users": "users",
                }.get(cmd, "menu")
                await self.dashboard(uid, action)
                return
            if cmd != "/start" and uid != self.admin:
                await self.send(uid, "Use /start to begin verification.")
                return
            old = await self.db.get(uid)
            prompt, answer, buttons = challenge()
            mid = await self.send(uid, prompt, buttons)
            await self.db.transition(user, old, "quiz", [mid], answer)

    async def invite(self, user, old, first):
        uid = user.id
        ids = []
        try:
            await self.send_invite(uid, first, ids)
            await self.db.transition(
                user, old, "invite", ids, event="correct" if first else "no"
            )
        except (TelegramAPIError, OSError):
            # A partial send isn't a completed step. Carry its IDs forward
            # for cleanup after a successful retry, keeping the prompt last.
            if ids:
                await self.db.track_partial(uid, old["messages"], ids)
            raise

    async def send_invite(self, uid, first, ids):
        if first:
            ids.append(await self.send(uid, INTRO))
            files = photos(self.folder)
            if files:
                media = [InputMediaPhoto(media=FSInputFile(f)) for f in files]
                try:
                    album = await self.bot.send_media_group(uid, media)
                    ids.extend(item.message_id for item in album)
                except TelegramBadRequest:
                    LOG.warning(
                        "Telegram rejected the album. Sending the invitation without photos."
                    )
        ids.append(
            await self.send(
                uid,
                "Join our free signal trading channel." if first else "Join @DrewFXHub",
                JOIN,
            )
        )

    async def callback(self, q: CallbackQuery):
        uid, m, data = q.from_user.id, q.message, q.data or ""
        if not isinstance(m, Message) or m.chat.type != "private" or m.chat.id != uid:
            return await q.answer("Open the bot in a private chat.")
        async with self.lock(uid):
            if (
                uid == self.admin
                and data.startswith("page:")
                and data[5:].isascii()
                and data[5:].isdigit()
                and len(data) <= 13
            ):
                await q.answer()
                return await self.dashboard(uid, "users", int(data[5:]))
            old = await self.db.get(uid)
            if old and m.message_id == old["messages"][-1]:
                if old["stage"] == "quiz" and data.startswith("sum:"):
                    if data != f"sum:{old['answer']}":
                        await q.answer("That’s incorrect. Try again.", show_alert=True)
                        return await self.db.wrong(uid)
                    await q.answer("Verified!")
                    return await self.invite(q.from_user, old, True)
                if old["stage"] == "question" and data in ("yes", "no"):
                    await q.answer()
                    if data == "no":
                        return await self.invite(q.from_user, old, False)
                    mid = await self.send(
                        uid,
                        "Tap below to open @drewFxx’s chat. Review the draft and press Send.\n\n"
                        + DRAFT,
                        DM,
                    )
                    await self.db.transition(
                        q.from_user, old, "contact", [m.message_id, mid], event="yes"
                    )
                    # Keep the question as a receipt and leave the channel
                    # accessible without presenting stale Yes/No buttons.
                    with suppress(TelegramAPIError):
                        await self.bot.edit_message_text(
                            QUESTION + "\n\nYou answered “Yes, I've joined.”",
                            chat_id=uid,
                            message_id=m.message_id,
                            reply_markup=JOIN,
                        )
                    return
            await q.answer("This step has expired. Use the latest message or /start.")

    async def run_job(self, job):
        uid = job["uid"]
        async with self.lock(uid):
            old = await self.db.get(uid)
            if not old:
                return
            try:
                prompt = None
                if job["ask"]:
                    # A reminder only adds the question. Even if sending fails,
                    # the user keeps their invitation and album.
                    if old["stage"] == "invite" and old["messages"] == job["messages"]:
                        prompt = await self.send(uid, QUESTION, CHECK)
                else:
                    retired = [
                        mid for mid in job["messages"] if mid not in old["messages"]
                    ]
                    for start in range(0, len(retired), 100):
                        with suppress(TelegramBadRequest):
                            await self.bot.delete_messages(
                                uid, retired[start : start + 100]
                            )
                await self.db.finish(job, prompt)
            except TelegramForbiddenError:
                await self.db.finish(job)
            except TelegramRetryAfter as e:
                await self.db.retry(job, e.retry_after + 1)
            except TelegramAPIError:
                if job["failures"] >= 5:
                    LOG.warning(
                        "Telegram job failed repeatedly. Use /start to restart the flow."
                    )
                    await self.db.finish(job)
                else:
                    await self.db.retry(job, 2 ** job["failures"])

    async def timers(self):
        while True:
            try:
                self.db.changed.clear()
                job = await self.db.next_job()
                if not job:
                    await self.db.changed.wait()
                elif (wait := job["due"] - time.time()) > 0:
                    with suppress(TimeoutError):
                        await asyncio.wait_for(self.db.changed.wait(), timeout=wait)
                else:
                    await self.run_job(job)
            except (DatabaseError, PoolTimeout, OSError) as exc:
                LOG.warning("Timer worker will retry after %s", type(exc).__name__)
                await asyncio.sleep(2)


async def clear_legacy_profile(bot):
    """Only the explicitly selected release may clear the old default profile."""
    target = os.getenv("CLEAR_PROFILE_COMMIT")
    if not target or target != os.getenv("RENDER_GIT_COMMIT"):
        return
    for field, clear, read in (
        (
            "short_description",
            bot.set_my_short_description,
            bot.get_my_short_description,
        ),
        ("description", bot.set_my_description, bot.get_my_description),
        ("name", bot.set_my_name, bot.get_my_name),
    ):
        try:
            try:
                await clear(**{field: ""})
            except TelegramBadRequest:
                # Some default fields may be mandatory. Verify the actual value.
                LOG.warning("Telegram rejected clearing profile field %s", field)
            current = getattr(await read(), field)
            LOG.warning("Profile check %s=%s", field, "present" if current else "empty")
        except (TelegramAPIError, OSError) as exc:
            LOG.warning("Profile check %s failed (%s)", field, type(exc).__name__)


async def main():
    logging.basicConfig(level=logging.WARNING)
    admin = int(os.environ["ADMIN_ID"])
    if admin <= 0:
        raise ValueError(
            "ADMIN_ID must be the administrator's positive numeric Telegram ID"
        )
    db = Store(os.environ["DATABASE_URL"])
    await db.open()
    try:
        async with Bot(os.environ["BOT_TOKEN"]) as bot:
            flow = Flow(bot, db, admin)
            dp = Dispatcher()
            dp.message.register(flow.message)
            dp.callback_query.register(flow.callback)
            await clear_legacy_profile(bot)
            await bot.set_my_commands(
                commands=[
                    BotCommand(command="start", description="Start verification"),
                    BotCommand(
                        command="privacy", description="How your information is used"
                    ),
                    BotCommand(command="forget", description="Delete your saved data"),
                    BotCommand(command="id", description="Show your Telegram ID"),
                ]
            )
            task = asyncio.create_task(flow.timers())
            try:
                await dp.start_polling(bot, close_bot_session=False)
            finally:
                task.cancel()
                with suppress(asyncio.CancelledError):
                    await task
    finally:
        await db.pool.close()


if __name__ == "__main__":
    asyncio.run(main())
