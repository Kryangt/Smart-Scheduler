"""Per-user Redis lease, renewed while a scheduling worker is running."""
import logging
import secrets
import threading
from contextlib import contextmanager

from fastapi import HTTPException

from backend.app.services.redis_client_service import RedisError, redis_client

LOCK_TTL_SECONDS = 60
RENEW_INTERVAL_SECONDS = 20

RELEASE_SCRIPT = """
if redis.call('get', KEYS[1]) == ARGV[1] then
    return redis.call('del', KEYS[1])
end
return 0
"""
RENEW_SCRIPT = """
if redis.call('get', KEYS[1]) == ARGV[1] then
    return redis.call('expire', KEYS[1], ARGV[2])
end
return 0
"""


class LockLost(RuntimeError):
    pass


class ScheduleLease:
    def __init__(self, key, token):
        self.key = key
        self.token = token
        self.stopped = threading.Event()
        self.lost = threading.Event()

    def check(self):
        if self.lost.is_set() or redis_client.get(self.key) != self.token:
            raise LockLost("Scheduling ownership was lost")

    def renew(self):
        while not self.stopped.wait(RENEW_INTERVAL_SECONDS):
            try:
                renewed = redis_client.eval(
                    RENEW_SCRIPT, 1, self.key, self.token, LOCK_TTL_SECONDS,
                )
            except RedisError:
                renewed = False
            if not renewed:
                self.lost.set()
                return


@contextmanager
def user_schedule_lock(user_id):
    key = f"schedule:lock:user:{user_id}"
    owner_token = secrets.token_hex(32)
    acquired = redis_client.set(key, owner_token, nx=True, ex=LOCK_TTL_SECONDS)
    if not acquired:
        raise HTTPException(409, detail="schedule_busy")
    lease = ScheduleLease(key, owner_token)
    renewal = threading.Thread(target=lease.renew, daemon=True)
    renewal.start()
    try:
        yield lease
    finally:
        lease.stopped.set()
        renewal.join(timeout=1)
        try:
            redis_client.eval(RELEASE_SCRIPT, 1, key, owner_token)
        except RedisError:
            logging.getLogger(__name__).warning("Could not release scheduling lease; TTL will expire")
