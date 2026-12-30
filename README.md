# Relaybox

A small service for sending webhooks when the receiving service may be offline. The API accepts events, stores them in PostgreSQL, and lets a separate worker deliver them. The caller does not wait for the remote server.

The API accepts an endpoint name instead of a URL. An operator configures the destination and signing secret. This avoids turning the API into an open HTTP proxy.

## Run locally

Requires Docker with the Compose plugin.

```sh
docker compose up --build
```

Open another terminal and enqueue an event:

```sh
curl -X POST http://localhost:8000/events \
  -H 'Authorization: Bearer local-demo-token' \
  -H 'Idempotency-Key: order-42-paid' \
  -H 'Content-Type: application/json' \
  -d '{"endpoint":"demo","payload":{"order":42,"type":"order.paid"}}'
```

The response contains a delivery ID. Use it to inspect the outcome:

```sh
curl http://localhost:8000/events/DELIVERY_ID \
  -H 'Authorization: Bearer local-demo-token'
docker compose logs receiver
```

Sending the same request with the same idempotency key returns the existing ID. Changing its payload or endpoint returns HTTP 409.

To try the retry path, stop the demo receiver, enqueue another event with a new key, and start the receiver again before the retry budget expires:

```sh
docker compose stop receiver
# Enqueue a new event as above, using a fresh idempotency key.
docker compose start receiver
```

The attempt history distinguishes a successful delivery from a retry, terminal failure, or expired lease. All timestamps are Unix seconds.

## Delivery behavior

- HTTP 2xx marks an event delivered.
- Connection errors, HTTP 408, 429, and 5xx are retried up to five total attempts. The delay starts at five seconds and doubles.
- Other HTTP responses are terminal failures. Redirects are not followed.
- Each request includes a stable event ID, a timestamp, and an HMAC-SHA256 signature built from the timestamp, a dot, and the raw body.

There is one deliberate trade-off: delivery is at least once, not exactly once. A worker can lose its lease or crash after sending a request but before recording the response. The recipient should use the event ID to deduplicate any repeated deliveries. The demo receiver verifies the signature and checks timestamp freshness, but only logs events, so it does not demonstrate persistent deduplication.

Workers claim due records using PostgreSQL row locks and `SKIP LOCKED`. They release the transaction before making the outbound request. Each claim receives a new lease token. A worker returning after its lease was reclaimed cannot overwrite the newer worker's result. An expired final attempt becomes a terminal failure because its actual outcome is unknown.

## Configuration

The Compose setup uses disposable demo credentials and exposes the API only on localhost. Outside this example, configure the following environment variables:

| Variable | Meaning |
| --- | --- |
| `DATABASE_URL` | SQLAlchemy PostgreSQL connection URL |
| `RELAY_API_TOKEN` | Bearer token used by the event API |
| `RELAY_ENDPOINTS` | JSON mapping of endpoint names to objects with `url` and `secret` |

For anything beyond local testing, use HTTPS and manage secrets separately. Restrict outbound network access to the configured receivers. The configured endpoints are trusted operator input; the service is not designed to safely accept arbitrary public URLs. 

## Tests

```sh
python -m venv .venv
source .venv/bin/activate
pip install '.[test]'
pytest -q
```

The tests use SQLite by default for a quick local check of the API, signatures, retry logic, and lease fencing. CI repeats them against PostgreSQL. SQLite does not reproduce PostgreSQL row-lock behavior. To run against a disposable PostgreSQL test database:

```sh
TEST_DATABASE_URL='postgresql+psycopg://test:test@localhost/relaybox_test' pytest -q
```

The fixture creates and drops the tables, so do not point it at a real database.

## Scope

This is a small standalone example, not a hosted delivery platform. It intentionally lacks tenant isolation, event retention, rate limiting, database migrations, and operational dashboards. A production deployment would also need receiver-side deduplication, metrics, and a policy for inspecting or replaying dead-letter events.
