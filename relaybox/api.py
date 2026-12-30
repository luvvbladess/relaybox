import hmac
import json
import time
from uuid import uuid4

from fastapi import Depends, FastAPI, Header, HTTPException, Response
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from .config import Settings
from .db import Attempt, Delivery, open_database


class Event(BaseModel):
    endpoint: str = Field(min_length=1, max_length=100)
    payload: dict


def create_app(settings=None, sessions=None):
    settings = settings or Settings.from_env()
    sessions = sessions or open_database(settings.database_url)[1]

    def authenticate(authorization: str = Header(default="")):
        if not hmac.compare_digest(authorization.encode(), f"Bearer {settings.api_token}".encode()):
            raise HTTPException(401, "Invalid token")

    app = FastAPI(title="Relaybox", dependencies=[Depends(authenticate)])

    @app.post("/events", status_code=202)
    def enqueue(event: Event, response: Response, idempotency_key: str = Header(min_length=1, max_length=200)):
        if event.endpoint not in settings.endpoints:
            raise HTTPException(422, "Unknown endpoint")
        if len(json.dumps(event.payload).encode()) > 65536:
            raise HTTPException(413, "Payload exceeds 64 KiB")
        delivery = Delivery(id=str(uuid4()), idempotency_key=idempotency_key, endpoint=event.endpoint,
                            payload=event.payload, status="pending", due_at=time.time())
        with sessions() as session:
            session.add(delivery)
            try:
                session.commit()
            except IntegrityError:
                session.rollback()
                existing = session.scalar(select(Delivery).where(Delivery.idempotency_key == idempotency_key))
                if existing is None:
                    raise
                if existing.endpoint != event.endpoint or existing.payload != event.payload:
                    raise HTTPException(409, "Idempotency key already used for a different event")
                response.status_code = 200
                return {"id": existing.id, "status": existing.status}
        return {"id": delivery.id, "status": delivery.status}

    @app.get("/events/{delivery_id}")
    def status(delivery_id: str):
        with sessions() as session:
            delivery = session.get(Delivery, delivery_id)
            if delivery is None:
                raise HTTPException(404, "Event not found")
            attempts = session.scalars(select(Attempt).where(Attempt.delivery_id == delivery_id)
                                       .order_by(Attempt.number)).all()
            return {"id": delivery.id, "endpoint": delivery.endpoint, "status": delivery.status,
                    "attempts": [{"number": a.number, "outcome": a.outcome, "http_status": a.http_status,
                                  "started_at": a.started_at, "finished_at": a.finished_at}
                                 for a in attempts]}

    return app
