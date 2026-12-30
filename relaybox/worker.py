import hashlib
import hmac
import json
import logging
import time
from dataclasses import dataclass
from uuid import uuid4

import httpx
from sqlalchemy import and_, or_, select

from .config import Settings
from .db import Attempt, Delivery, open_database

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class Work:
    id: str
    endpoint: str
    payload: dict
    attempt: int
    token: str


def signature(secret, timestamp, body):
    message = str(timestamp).encode() + b"." + body
    return hmac.new(secret.encode(), message, hashlib.sha256).hexdigest()


def retry_delay(attempt):
    return min(5 * 2 ** (attempt - 1), 300)


def claim(sessions, settings, now):
    # Workers reserve rows in a short transaction. HTTP happens after commit.
    with sessions.begin() as session:
        row = session.scalar(
            select(Delivery).where(or_(
                and_(Delivery.status == "pending", Delivery.due_at <= now),
                and_(Delivery.status == "processing", Delivery.lease_until <= now),
            )).order_by(Delivery.due_at, Delivery.id).limit(1).with_for_update(skip_locked=True)
        )
        if row is None:
            return None
        if row.status == "processing":
            previous = session.get(Attempt, (row.id, row.attempt))
            previous.outcome = "lease_expired"
            previous.finished_at = now
            if row.attempt >= settings.max_attempts:
                row.status = "failed"
                row.lease_until = None
                row.lease_token = None
                return None
        row.status = "processing"
        row.attempt += 1
        row.lease_until = now + settings.lease_seconds
        row.lease_token = str(uuid4())
        session.add(Attempt(delivery_id=row.id, number=row.attempt, started_at=now, outcome="processing"))
        return Work(row.id, row.endpoint, row.payload, row.attempt, row.lease_token)


def finish(sessions, settings, work, now, status_code=None, error=None):
    with sessions.begin() as session:
        row = session.scalar(select(Delivery).where(Delivery.id == work.id).with_for_update())
        if row is None or row.lease_token != work.token:
            # A different worker reclaimed this lease. Its state wins.
            return False
        attempt = session.get(Attempt, (work.id, work.attempt))
        attempt.finished_at = now
        attempt.http_status = status_code
        attempt.detail = error
        succeeded = status_code is not None and 200 <= status_code < 300
        retryable = status_code is None or status_code in (408, 429) or (500 <= status_code < 600)
        if succeeded:
            row.status = "delivered"
        elif retryable and row.attempt < settings.max_attempts:
            row.status = "pending"
            row.due_at = now + retry_delay(row.attempt)
        else:
            row.status = "failed"
        attempt.outcome = {"delivered": "delivered", "pending": "retry", "failed": "failed"}[row.status]
        row.lease_until = None
        row.lease_token = None
        return True


def process_one(sessions, settings, client, clock=time.time):
    work = claim(sessions, settings, clock())
    if work is None:
        return False
    endpoint = settings.endpoints.get(work.endpoint)
    if endpoint is None:
        finish(sessions, settings, work, clock(), status_code=400, error="endpoint removed")
        return True
    body = json.dumps(work.payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()
    timestamp = int(clock())
    headers = {"Content-Type": "application/json", "X-Relay-Event": work.id,
               "X-Relay-Timestamp": str(timestamp),
               "X-Relay-Signature": signature(endpoint.secret, timestamp, body)}
    try:
        # Only the response status is needed. Do not buffer an arbitrary response body.
        with client.stream("POST", endpoint.url, content=body, headers=headers) as response:
            status = response.status_code
        finish(sessions, settings, work, clock(), status_code=status)
    except httpx.RequestError as exc:
        finish(sessions, settings, work, clock(), error=type(exc).__name__)
    return True


def main():
    logging.basicConfig(level=logging.INFO)
    settings = Settings.from_env()
    _, sessions = open_database(settings.database_url)
    with httpx.Client(timeout=10, follow_redirects=False, trust_env=False) as client:
        while True:
            if not process_one(sessions, settings, client):
                time.sleep(1)


if __name__ == "__main__":
    main()
