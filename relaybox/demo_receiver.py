import hmac
import os
import time

from fastapi import FastAPI, Header, HTTPException, Request

from .worker import signature

app = FastAPI(title="Demo receiver")


@app.post("/events")
async def receive(request: Request, x_relay_event: str = Header(),
                  x_relay_timestamp: int = Header(), x_relay_signature: str = Header()):
    body = await request.body()
    expected = signature(os.environ["DEMO_SIGNING_SECRET"], x_relay_timestamp, body)
    if abs(time.time() - x_relay_timestamp) > 300 or not hmac.compare_digest(expected.encode(), x_relay_signature.encode()):
        raise HTTPException(401, "Invalid signature")
    print(f"received {x_relay_event}: {body.decode()}", flush=True)
    return {"received": x_relay_event}
