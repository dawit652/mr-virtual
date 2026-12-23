"""A job that has to be done by one server process at a time.

Every process starts one, but only the process holding the job's lock in PostgreSQL does anything. All the work goes
through the connection that holds the lock, so a process that lost the lock can't do any. If it stops, or its computer
disappears, PostgreSQL frees the lock within seconds and another process carries on from what the tables say: every
step is one transaction, and the database refuses to do any step twice.
"""
import asyncio
import time

from .db import log, stay_connected

RETRY = 5  # seconds before trying a round again after an error


class Duty:
    name = lock = None
    gone = "5s"  # how long a process may be silent before PostgreSQL gives its job to another

    def __init__(self, url):
        self.url = url
        self.stuck = {}  # round id -> when to try it again

    async def tick(self, db):
        """Do what is due now. Returns whether there is more to do right away."""
        raise NotImplementedError

    async def run(self):
        # If this computer vanishes, the timeouts are what end its session and free the lock.
        await stay_connected(self.name, self.url, self.lead, idle_session_timeout=self.gone,
                             idle_in_transaction_session_timeout=self.gone)

    async def lead(self, db):
        while not await db.fetchval("SELECT pg_try_advisory_lock($1, $2)", *self.lock):
            await asyncio.sleep(1)
        log.info("This process runs the %s now", self.name)
        while True:
            more = await self.tick(db)
            await asyncio.sleep(0 if more else 0.1)

    async def attempt(self, db, r, step):
        """Run a step on a round. An error is logged and tried again later, without holding up other rounds."""
        if time.monotonic() < self.stuck.get(r["id"], 0):
            return False
        try:
            result = await step(db, r)
        except Exception as e:
            if db.is_closed():
                raise
            self.explain(r, e)
            self.stuck[r["id"]] = time.monotonic() + RETRY
            return False
        self.stuck.pop(r["id"], None)
        return result

    def explain(self, r, e):
        log.error("%s is stuck; trying again in %s s", r["id"], RETRY, exc_info=e)
