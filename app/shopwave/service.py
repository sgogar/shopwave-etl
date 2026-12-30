"""Cloud Run service.

POST /events/gcs       Pub/Sub push: a file arrived in the landing bucket -> validate it now
POST /orders           Order API: check one order and publish it (needs X-API-Key)
POST /simulate/orders  Cloud Scheduler: publish test order events
POST /simulate/stores  Cloud Scheduler: play the store managers and upload daily files

The service is private. Cloud Run checks the caller's identity token before any
request reaches this code.
"""
import hmac
import json
import os
from datetime import date, datetime, timedelta, timezone

from flask import Flask, jsonify, request

from .generator import order_messages, store_files
from .reference import Reference
from .validate import Buckets, Rules, process_file

ORDER_FIELDS = {"event_id": str, "event_ts": str, "order_id": str, "line_number": int, "product_id": str,
                "quantity": int, "unit_price": str, "payment_status": str}


def log(severity, message, **fields):
    """Cloud Logging reads one JSON object per line as a structured log entry."""
    print(json.dumps({"severity": severity, "message": message, **fields}), flush=True)


class PubSubPublisher:
    def __init__(self, topic):
        from google.cloud import pubsub_v1
        self._client, self._topic = pubsub_v1.PublisherClient(), topic

    def publish(self, messages, **attributes):
        futures = [self._client.publish(self._topic, m, **attributes) for m in messages]
        for future in futures:
            future.result(timeout=30)   # raise here, so the caller sees a failure and retries


def create_app(storage=None, publisher=None, env=os.environ):
    app = Flask(__name__)
    buckets = Buckets(env["LANDING_BUCKET"], env["PROCESSED_BUCKET"], env["REJECTED_BUCKET"])
    rules = Rules.from_json(env.get("VALIDATION_CONFIG"))
    api_key = env["ORDERS_API_KEY"].strip()
    ref = Reference.load()
    if storage is None:
        from .storage import GcsStorage
        storage = GcsStorage()
    if publisher is None:
        publisher = PubSubPublisher(env["ORDERS_TOPIC"])

    @app.get("/health")
    def health():
        return "ok"

    @app.post("/events/gcs")
    def file_arrived():
        envelope = request.get_json(silent=True)
        message = envelope.get("message") if isinstance(envelope, dict) else None
        if not isinstance(message, dict):
            return jsonify(error="not a Pub/Sub push message"), 400
        attributes = message.get("attributes") or {}
        name, bucket = attributes.get("objectId", ""), attributes.get("bucketId")
        if attributes.get("eventType") != "OBJECT_FINALIZE" or bucket != buckets.landing or name.endswith("/"):
            return "", 204   # nothing to do; a 2xx tells Pub/Sub not to send it again
        manifest = process_file(storage, buckets, name, ref, rules)
        if manifest is None:
            log("WARNING", "file no longer exists", file=name)
            return "", 204
        log("WARNING" if manifest.status == "rejected" else "INFO", f"file {manifest.status}",
            file=name, rows_in=manifest.rows_in, rows_valid=manifest.rows_valid,
            rows_rejected=manifest.rows_rejected, reasons=manifest.reasons)
        return "", 204

    @app.post("/orders")
    def create_order():
        if not hmac.compare_digest(request.headers.get("X-API-Key", "").encode(), api_key.encode()):
            return jsonify(error="invalid API key"), 401
        order = request.get_json(silent=True)
        if not isinstance(order, dict):
            return jsonify(error="body must be a JSON object"), 400
        # bool is a subclass of int in Python, so compare the exact type.
        wrong = [f for f, kind in ORDER_FIELDS.items() if type(order.get(f)) is not kind]
        if wrong:
            return jsonify(error="missing or wrong type", fields=wrong), 422
        publisher.publish([json.dumps(order).encode()], source="api")
        return jsonify(status="accepted", event_id=order["event_id"]), 202

    @app.post("/simulate/orders")
    def simulate_orders():
        count = min(request.args.get("count", 25, type=int), 2000)
        day = request.args.get("date", type=date.fromisoformat)
        messages = order_messages(count, ref, day)
        publisher.publish(messages, source="simulator")
        log("INFO", "simulated orders", published=len(messages))
        return jsonify(published=len(messages))

    @app.post("/simulate/stores")
    def simulate_stores():
        yesterday = datetime.now(timezone.utc).date() - timedelta(days=1)
        day = request.args.get("date", yesterday, type=date.fromisoformat)
        files = store_files(day, ref)
        for name, text in files.items():
            storage.write(buckets.landing, name, text)
        log("INFO", "simulated store files", date=str(day), files=len(files))
        return jsonify(date=str(day), files=sorted(files))

    return app
