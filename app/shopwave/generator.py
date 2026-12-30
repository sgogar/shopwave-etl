"""Make realistic test data: daily store files and online order events, with some defects.

Store files are seeded by date, so the same date always gives the same files.
"""
import csv
import io
import json
import random
import uuid
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal

from .validate import REQUIRED_COLUMNS


def store_files(day, ref, rows_per_store=200, defects=True):
    """Return {object_name: csv_text} for one day. With defects on:
    the second store has a few bad rows, and the last store's file is missing a column."""
    files = {}
    stores = sorted(ref.stores)
    products = sorted(ref.prices)
    for position, store in enumerate(stores):
        rng = random.Random(f"{day}-{store}")
        rows, transaction = [], 0
        while len(rows) < rows_per_store:
            transaction += 1
            moment = datetime.combine(day, time(9), timezone.utc) + timedelta(seconds=rng.randrange(12 * 3600))
            method = rng.choice(["card", "card", "cash", "mobile"])
            for line in range(1, rng.randint(1, 4) + 1):
                product = rng.choice(products)
                quantity, price = rng.randint(1, 4), ref.prices[product]
                discount = round(price * quantity * Decimal("0.10"), 2) if rng.random() < 0.15 else Decimal("0.00")
                rows.append({"transaction_id": f"{store}-{day:%Y%m%d}-{transaction:05d}", "line_number": line,
                             "sale_ts": moment.isoformat(), "store_id": store, "product_id": product,
                             "quantity": quantity, "unit_price": f"{price:.2f}",
                             "discount_amount": f"{discount:.2f}", "payment_method": method})
        rows = rows[:rows_per_store]
        columns = REQUIRED_COLUMNS
        if defects and position == 1 and len(rows) >= 50:
            rows[3]["quantity"] = "-2"
            rows[10]["product_id"] = "P999"
            rows[20]["unit_price"] = "abc"
            rows[30]["sale_ts"] = (datetime.combine(day, time(12)) - timedelta(days=3)).isoformat()
            rows.append(dict(rows[0]))
        if defects and position == len(stores) - 1:
            columns = [c for c in REQUIRED_COLUMNS if c != "unit_price"]
        out = io.StringIO()
        writer = csv.DictWriter(out, columns, extrasaction="ignore", lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)
        files[f"sales/dt={day}/sales_{store}_{day:%Y%m%d}.csv"] = out.getvalue()
    return files


def order_event(rng, ref, moment):
    product = rng.choice(sorted(ref.prices))
    return {"event_id": str(uuid.UUID(int=rng.getrandbits(128), version=4)),
            "event_ts": moment.isoformat(), "order_id": f"W{rng.getrandbits(40):011x}", "line_number": 1,
            "customer_id": f"C{rng.randrange(1, 5000):05d}", "product_id": product,
            "quantity": rng.randint(1, 3), "unit_price": f"{ref.prices[product]:.2f}",
            "discount_amount": "0.00", "payment_status": "failed" if rng.random() < 0.04 else "paid"}


def order_messages(count, ref, day=None, bad=True, seed=None):
    """Return a list of message bodies (bytes) for the orders topic.

    With bad=True the batch also holds:
      * broken messages that BigQuery cannot store -> they reach the dead-letter topic
      * messages that store fine but break a business rule -> rejected in staging
      * exact duplicates, as at-least-once delivery can produce -> removed in staging
    """
    rng = random.Random(seed)
    now = datetime.now(timezone.utc)

    def moment():
        if day is None:
            return now - timedelta(seconds=rng.randrange(60))
        start = datetime.combine(day, time(0), timezone.utc)
        length = min(86400, max(1, int((now - start).total_seconds())))   # never in the future
        return start + timedelta(seconds=rng.randrange(length))

    messages = [json.dumps(order_event(rng, ref, moment())).encode() for _ in range(count)]
    if bad and messages:
        for i in range(max(1, count // 25)):
            broken = order_event(rng, ref, moment())
            if i % 3 == 0:
                broken["quantity"] = "two"
                messages.append(json.dumps(broken).encode())
            elif i % 3 == 1:
                del broken["event_id"]
                messages.append(json.dumps(broken).encode())
            else:
                messages.append(b'{"event_id": "cut-off')
            wrong = order_event(rng, ref, moment())
            wrong.update({"quantity": -1} if i % 2 == 0 else {"product_id": "P999"})
            messages.append(json.dumps(wrong).encode())
            messages.append(messages[rng.randrange(count)])
    rng.shuffle(messages)
    return messages


def main():
    import argparse
    from pathlib import Path

    from .reference import Reference

    parser = argparse.ArgumentParser(description="Write store sales files to a local folder.")
    parser.add_argument("--date", type=date.fromisoformat, required=True)
    parser.add_argument("--days", type=int, default=1, help="number of days, starting at --date")
    parser.add_argument("--out", required=True)
    parser.add_argument("--rows", type=int, default=200)
    parser.add_argument("--clean", action="store_true", help="no defects")
    args = parser.parse_args()
    ref = Reference.load()
    for offset in range(args.days):
        for name, text in store_files(args.date + timedelta(days=offset), ref, args.rows, not args.clean).items():
            path = Path(args.out) / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)
            print(path)


if __name__ == "__main__":
    main()
