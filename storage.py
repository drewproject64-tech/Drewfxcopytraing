"""Private user directory, aggregate counters and restart-safe Telegram timers."""

import asyncio
import time

from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool

SCHEMA = """
CREATE TABLE IF NOT EXISTS drewcopy_users (
    uid bigint PRIMARY KEY,
    username text, full_name text NOT NULL, lang text,
    first_seen timestamptz NOT NULL DEFAULT now(),
    last_seen timestamptz NOT NULL DEFAULT now(),
    starts integer NOT NULL DEFAULT 0,
    wrong integer NOT NULL DEFAULT 0,
    verified integer NOT NULL DEFAULT 0,
    declined integer NOT NULL DEFAULT 0,
    confirmed integer NOT NULL DEFAULT 0,
    stage text NOT NULL,
    answer integer,
    messages bigint[] NOT NULL
);
CREATE INDEX IF NOT EXISTS drewcopy_recent ON drewcopy_users(last_seen DESC, uid);
CREATE TABLE IF NOT EXISTS drewcopy_jobs (
    id bigserial PRIMARY KEY,
    uid bigint NOT NULL REFERENCES drewcopy_users(uid) ON DELETE CASCADE,
    due double precision NOT NULL,
    messages bigint[] NOT NULL,
    ask boolean NOT NULL,
    failures integer NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS drewcopy_due ON drewcopy_jobs(due);
"""


class Store:
    def __init__(self, dsn):
        self.pool = AsyncConnectionPool(
            dsn,
            min_size=0,
            max_size=6,
            open=False,
            timeout=15,
            check=AsyncConnectionPool.check_connection,
            kwargs={"row_factory": dict_row, "prepare_threshold": None},
        )
        self.changed = asyncio.Event()

    async def open(self):
        await self.pool.open()
        async with self.pool.connection() as db:
            await db.execute(SCHEMA)

    async def one(self, sql, args=()):
        async with self.pool.connection() as db:
            cursor = await db.execute(sql, args)
            if cursor.description:
                return await cursor.fetchone()

    async def get(self, uid):
        return await self.one("SELECT * FROM drewcopy_users WHERE uid=%s", (uid,))

    async def wrong(self, uid):
        await self.one(
            "UPDATE drewcopy_users SET wrong=wrong+1, last_seen=now() WHERE uid=%s",
            (uid,),
        )

    async def forget(self, uid):
        async with self.pool.connection() as db:
            cur = await db.execute(
                """
                SELECT messages FROM drewcopy_users WHERE uid=%s
                UNION ALL SELECT messages FROM drewcopy_jobs WHERE uid=%s
            """,
                (uid, uid),
            )
            ids = {mid for row in await cur.fetchall() for mid in row["messages"]}
            await db.execute("DELETE FROM drewcopy_users WHERE uid=%s", (uid,))
        self.changed.set()
        return sorted(ids)

    async def track_partial(self, uid, current, sent):
        await self.one(
            """UPDATE drewcopy_users SET messages=%s
               WHERE uid=%s AND messages=%s::bigint[]""",
            ([*sent, *current], uid, current),
        )

    async def transition(self, user, old, stage, messages, answer=None, event=None):
        """Called only after Telegram accepts the user's next requested message."""
        now = time.time()
        uid = user.id
        async with self.pool.connection() as db:
            await db.execute(
                """
                INSERT INTO drewcopy_users AS u
                    (uid, username, full_name, lang, stage, messages, answer,
                     starts, verified, declined, confirmed)
                VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
                ON CONFLICT (uid) DO UPDATE SET
                    username=excluded.username, full_name=excluded.full_name, lang=excluded.lang,
                    stage=excluded.stage, messages=excluded.messages, answer=excluded.answer,
                    last_seen=now(), starts=u.starts+excluded.starts,
                    verified=u.verified+excluded.verified, declined=u.declined+excluded.declined,
                    confirmed=u.confirmed+excluded.confirmed
            """,
                (
                    uid,
                    user.username,
                    user.full_name,
                    user.language_code,
                    stage,
                    messages,
                    answer,
                    int(stage == "quiz"),
                    int(event == "correct"),
                    int(event == "no"),
                    int(event == "yes"),
                ),
            )
            enqueue = (
                "INSERT INTO drewcopy_jobs(uid,due,messages,ask) VALUES (%s,%s,%s,%s)"
            )
            # The last ID is the current prompt. Keep IDs carried into the new
            # step, and never put a completed flow's final pair on a timer.
            if old and old["stage"] != "contact":
                retired = [mid for mid in old["messages"] if mid not in messages]
                if retired:
                    await db.execute(enqueue, (uid, now + 10, retired, False))
            if stage == "invite":
                await db.execute(enqueue, (uid, now + 5, messages, True))
        self.changed.set()

    async def next_job(self):
        return await self.one("SELECT * FROM drewcopy_jobs ORDER BY due,id LIMIT 1")

    async def finish(self, job, prompt=None):
        async with self.pool.connection() as db:
            if prompt is not None:
                await db.execute(
                    """
                    UPDATE drewcopy_users SET stage='question', messages=%s
                    WHERE uid=%s AND stage='invite' AND messages=%s::bigint[]
                """,
                    ([*job["messages"], prompt], job["uid"], job["messages"]),
                )
            await db.execute("DELETE FROM drewcopy_jobs WHERE id=%s", (job["id"],))

    async def retry(self, job, delay):
        await self.one(
            "UPDATE drewcopy_jobs SET failures=failures+1, due=%s WHERE id=%s",
            (time.time() + delay, job["id"]),
        )

    async def stats(self, admin):
        return await self.one(
            """
            SELECT count(*) AS total, coalesce(sum(starts),0) AS starts,
                count(*) FILTER (WHERE first_seen >= date_trunc('day',now(),'UTC')) AS today,
                count(*) FILTER (WHERE last_seen >= now()-interval '24 hours') AS active,
                coalesce(sum(wrong),0) AS wrong,
                count(*) FILTER (WHERE verified>0) AS verified,
                count(*) FILTER (WHERE declined>0) AS declined,
                count(*) FILTER (WHERE confirmed>0) AS confirmed
            FROM drewcopy_users WHERE uid<>%s
        """,
            (admin,),
        )

    async def recent(self, admin, page):
        async with self.pool.connection() as db:
            cur = await db.execute(
                """
                SELECT uid,username,full_name,lang,stage,starts,confirmed,
                    first_seen AT TIME ZONE 'UTC' AS first_seen,
                    last_seen AT TIME ZONE 'UTC' AS last_seen
                FROM drewcopy_users WHERE uid<>%s
                ORDER BY last_seen DESC,uid LIMIT 9 OFFSET %s
            """,
                (admin, page * 8),
            )
            return await cur.fetchall()
