"""Per-user Redis lock shared by API instances using the same Redis database.

The lock expires after 60 seconds and is not renewed automatically.
"""
import secrets
from contextlib import contextmanager

from fastapi import HTTPException

from backend.app.services.redis_client_service import redis_client

LOCK_TTL_SECONDS = 60

RELEASE_SCRIPT = """
if redis.call('get', KEYS[1]) == ARGV[1] then
    return redis.call('del', KEYS[1])
end
return 0
"""


@contextmanager
def user_schedule_lock(user_id):
    key = f"schedule:lock:user:{user_id}"
    owner_token = secrets.token_hex(32)
    acquired = redis_client.set(key, owner_token, nx=True, ex=LOCK_TTL_SECONDS)
    if not acquired:
        raise HTTPException(409, detail="schedule_busy")

    try:
        yield
    finally:
        redis_client.eval(RELEASE_SCRIPT, 1, key, owner_token)
