import json

import pytest

from shopwave.generator import order_event, order_messages, store_files
from shopwave.reference import Reference
from shopwave.service import create_app
from shopwave.storage import LocalStorage

REF = Reference.load()
ENV = {"LANDING_BUCKET": "landing", "PROCESSED_BUCKET": "processed", "REJECTED_BUCKET": "rejected",
       "ORDERS_API_KEY": "test-key\n", "ORDERS_TOPIC": "unused"}
ORDER = {"event_id": "e1", "event_ts": "2026-12-27T10:00:00+00:00", "order_id": "W1", "line_number": 1,
         "product_id": "P001", "quantity": 1, "unit_price": "79.00", "payment_status": "paid"}


class FakePublisher:
    def __init__(self):
        self.messages = []

    def publish(self, messages, **attributes):
        self.messages += messages


@pytest.fixture
def world(tmp_path):
    storage, publisher = LocalStorage(tmp_path), FakePublisher()
    return create_app(storage, publisher, ENV).test_client(), storage, publisher


def push(name, event="OBJECT_FINALIZE", bucket="landing"):
    return {"message": {"attributes": {"eventType": event, "bucketId": bucket, "objectId": name}, "data": ""}}


def test_file_arrival(world):
    client, storage, _ = world
    client.post("/simulate/stores?date=2026-12-27")
    assert len(storage.list("landing", "sales/dt=2026-12-27/")) == 6
    name = "sales/dt=2026-12-27/sales_S01_20261227.csv"
    assert client.post("/events/gcs", json=push(name)).status_code == 204
    assert storage.read("processed", "sales/dt=2026-12-27/S01.csv")


@pytest.mark.parametrize("body,status", [
    (push("gone.csv"), 204), (push("x.csv", event="OBJECT_DELETE"), 204),
    (push("x.csv", bucket="processed"), 204), ({"no": "message"}, 400), ([1], 400),
])
def test_other_events_change_nothing(world, body, status):
    client, storage, _ = world
    assert client.post("/events/gcs", json=body).status_code == status
    assert storage.list("processed", "") == {}


def test_order_api(world):
    client, _, publisher = world
    key = {"X-API-Key": "test-key"}
    assert client.post("/orders", json=ORDER).status_code == 401
    assert client.post("/orders", json=ORDER, headers={"X-API-Key": "é"}).status_code == 401
    assert client.post("/orders", json=[1], headers=key).status_code == 400
    assert client.post("/orders", json={**ORDER, "quantity": True}, headers=key).status_code == 422
    assert publisher.messages == []
    assert client.post("/orders", json=ORDER, headers=key).status_code == 202
    assert json.loads(publisher.messages[0]) == ORDER


def test_simulated_orders(world):
    client, _, publisher = world
    assert client.post("/simulate/orders?count=100").get_json()["published"] == 112
    assert len(publisher.messages) == 112


def test_generators_are_stable():
    from datetime import date
    assert store_files(date(2026, 12, 27), REF) == store_files(date(2026, 12, 27), REF)
    assert len(order_messages(10, REF, bad=False)) == 10
