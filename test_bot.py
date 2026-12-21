"""No Telegram requests. Integration tests require an empty, disposable test DB."""

import asyncio
import os
import tempfile
import time
import unittest
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from aiogram import Bot, Dispatcher
from aiogram.types import Message, Update

from bot import CHANNEL, DRAFT, Flow, challenge, photos
from storage import Store

DSN = os.getenv("TEST_DATABASE_URL")
ADMIN = 900001
USER = 900002


class FakeBot(Bot):
    def __init__(self):
        super().__init__("123456:dummy")
        self.calls = []
        self.mid = 100

    async def __call__(self, method, request_timeout=None):
        self.calls.append(method)

        def sent():
            self.mid += 1
            return Message(
                message_id=self.mid,
                date=1,
                chat={"id": method.chat_id, "type": "private"},
            )

        if method.__api_method__ == "sendMessage":
            return sent()
        if method.__api_method__ == "sendMediaGroup":
            return [sent() for _ in method.media]
        if method.__api_method__ in ("deleteMessages", "answerCallbackQuery"):
            return True
        raise AssertionError(method.__api_method__)

    def items(self, name):
        return [m for m in self.calls if m.__api_method__ == name]


class Verification(unittest.TestCase):
    def test_options(self):
        for _ in range(100):
            prompt, correct, keyboard = challenge()
            a, b = prompt.split("What is ")[1].split("?")[0].split(" + ")
            self.assertEqual(int(a) + int(b), correct)
            row = keyboard.inline_keyboard[0]
            self.assertEqual(len(row), 3)
            self.assertEqual(len({x.text for x in row}), 3)
            self.assertIn(str(correct), [x.text for x in row])
            self.assertTrue(all(x.callback_data == "sum:" + x.text for x in row))

    def test_photos(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            for f in ("4.jpg", "2.PNG", "3.jpeg", "1.jpg", "intro.txt"):
                (folder / f).write_bytes(b"test")
            self.assertFalse(photos(folder))
            (folder / "5.jpg").write_bytes(b"test")
            self.assertEqual([f.stem for f in photos(folder)], list("12345"))


@unittest.skipUnless(DSN, "Set TEST_DATABASE_URL to a disposable *_test database")
class Workflow(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.assertTrue(urlparse(DSN).path.endswith("_test"))
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.folder = Path(self.tmp.name)
        self.db = Store(DSN)
        await self.db.open()
        self.addAsyncCleanup(self.db.pool.close)
        await self.db.one("TRUNCATE drewcopy_jobs,drewcopy_users")
        self.bot = FakeBot()
        self.addAsyncCleanup(self.bot.session.close)
        self.flow = Flow(self.bot, self.db, ADMIN, self.folder)
        self.dp = Dispatcher()
        self.dp.message.register(self.flow.message)
        self.dp.callback_query.register(self.flow.callback)

    async def feed(self, text, uid=USER, mid=None, group=False):
        user = {
            "id": uid,
            "is_bot": False,
            "first_name": "Ada",
            "username": "ada_test",
            "language_code": "en",
        }
        message = {
            "from": user,
            "chat": {
                "type": "group" if group else "private",
                "id": -1 if group else uid,
            },
            "message_id": mid or 1,
            "date": 1,
            "text": text,
        }
        data = (
            {"message": message}
            if not mid
            else {
                "callback_query": {
                    "from": user,
                    "id": "abc",
                    "chat_instance": "x",
                    "message": message,
                    "data": text,
                }
            }
        )
        await self.dp.feed_update(
            self.bot, Update.model_validate({"update_id": 1, **data})
        )

    async def tap(self, data, uid=USER):
        row = await self.db.get(uid)
        await self.feed(data, uid, row["messages"][-1])

    async def verify(self, uid=USER):
        await self.feed("/preview" if uid == ADMIN else "/start", uid)
        row = await self.db.get(uid)
        await self.tap(f"sum:{row['answer']}", uid)

    async def invite_job(self):
        job = await self.db.one(
            "SELECT * FROM drewcopy_jobs WHERE ask ORDER BY id LIMIT 1"
        )
        await self.flow.run_job(job)
        return job

    async def test_full_flow(self):
        for n in range(5):
            (self.folder / f"{n}.jpg").write_bytes(b"test")
        await self.feed("/start")
        row = await self.db.get(USER)
        mid = row["messages"][0]
        await self.tap("yes")
        await self.tap("sum:999")
        self.assertEqual(len(self.bot.items("sendMessage")), 1)
        before = time.time()
        await asyncio.gather(
            *(self.feed(f"sum:{row['answer']}", USER, mid) for _ in range(2))
        )
        self.assertEqual(len(self.bot.items("sendMediaGroup")), 1)
        self.assertEqual(len(self.bot.items("sendMediaGroup")[0].media), 5)
        self.assertEqual(
            self.bot.items("sendMessage")[-1].reply_markup.inline_keyboard[0][0].url,
            CHANNEL,
        )
        job = await self.invite_job()
        self.assertEqual(len(job["messages"]), 7)
        self.assertEqual(
            self.bot.items("deleteMessages")[-1].message_ids, job["messages"]
        )
        self.assertTrue(before + 5 <= job["due"] <= time.time() + 5.01)
        cleanup = await self.db.next_job()
        self.assertEqual(cleanup["messages"], [mid])
        self.assertTrue(before + 10 <= cleanup["due"] <= time.time() + 10.01)
        await self.flow.run_job(cleanup)
        await self.tap("no")
        self.assertEqual(len(self.bot.items("sendMediaGroup")), 1)
        self.assertEqual(len((await self.invite_job())["messages"]), 1)
        await self.tap("yes")
        link = urlparse(
            self.bot.items("sendMessage")[-1].reply_markup.inline_keyboard[0][0].url
        )
        self.assertEqual(link.path, "/drewFxx")
        self.assertEqual(parse_qs(link.query)["text"], [DRAFT])
        self.assertEqual((await self.db.get(USER))["stage"], "contact")
        self.assertEqual(
            await self.db.stats(ADMIN),
            {
                "total": 1,
                "starts": 1,
                "wrong": 1,
                "today": 1,
                "active": 1,
                "verified": 1,
                "declined": 1,
                "confirmed": 1,
            },
        )

    async def test_admin_and_privacy(self):
        await self.feed("/start")
        await self.feed("/admin")
        await self.feed("Users & Stats")
        await self.feed("View Users")
        await self.feed("page:0", USER, 1)
        count = len(self.bot.items("sendMessage"))
        await self.feed("/admin", ADMIN, group=True)
        self.assertEqual(count, len(self.bot.items("sendMessage")))
        self.assertFalse(any(m.protect_content for m in self.bot.items("sendMessage")))
        await self.feed("/admin", ADMIN)
        await self.feed("Users & Stats", ADMIN)
        await self.feed("/users", ADMIN)
        self.assertIn("Self-reported", self.bot.items("sendMessage")[-2].text)
        self.assertIn("@ada_test", self.bot.items("sendMessage")[-1].text)
        self.assertTrue(self.bot.items("sendMessage")[-1].protect_content)
        await self.verify(ADMIN)
        self.assertEqual((await self.db.stats(ADMIN))["total"], 1)
        await self.feed("/forget")
        self.assertIsNone(await self.db.get(USER))

    async def test_restart_and_stale_timers(self):
        await self.verify()
        self.assertFalse(self.bot.items("sendMediaGroup"))
        await self.feed("/start")
        await self.invite_job()
        row = await self.db.get(USER)
        self.assertEqual((row["stage"], row["starts"]), ("quiz", 2))
        await self.tap(f"sum:{row['answer']}")
        await self.db.one("UPDATE drewcopy_jobs SET due=0 WHERE ask")
        worker = asyncio.create_task(Flow(self.bot, self.db, ADMIN).timers())
        try:
            async with asyncio.timeout(5):
                while (await self.db.get(USER))["stage"] != "question":
                    await asyncio.sleep(0.03)
        finally:
            worker.cancel()
            await asyncio.gather(worker, return_exceptions=True)
        await self.tap("no")
        await self.feed("/forget")
        self.assertIsNone(await self.db.next_job())

    async def test_pages(self):
        for i in range(9):
            await self.feed("/start", USER + i)
        await self.feed("/users", ADMIN)
        self.assertEqual(
            self.bot.items("sendMessage")[-1]
            .reply_markup.inline_keyboard[0][0]
            .callback_data,
            "page:1",
        )
        await self.feed("page:1", ADMIN, self.bot.mid)
        self.assertIn("Page 2", self.bot.items("sendMessage")[-1].text)

    async def test_real_timers(self):
        worker = asyncio.create_task(self.flow.timers())
        try:
            await self.verify()
            start = time.monotonic()
            async with asyncio.timeout(15):
                while len(self.bot.items("deleteMessages")) < 1:
                    await asyncio.sleep(0.05)
                self.assertGreaterEqual(time.monotonic() - start, 4.5)
                self.assertEqual((await self.db.get(USER))["stage"], "question")
                self.assertLess(time.monotonic() - start, 9)
                while len(self.bot.items("deleteMessages")) < 2:
                    await asyncio.sleep(0.05)
                self.assertGreaterEqual(time.monotonic() - start, 9.5)
        finally:
            worker.cancel()
            await asyncio.gather(worker, return_exceptions=True)
