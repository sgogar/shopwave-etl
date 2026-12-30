"""Validate one store sales file and route it: landing -> processed or rejected.

Output names depend only on store and date, so processing the same file twice, or
receiving the same notification twice, gives the same result. The newest upload for
a store and date always wins.
"""
import csv
import io
import json
import re
from dataclasses import asdict, dataclass, field
from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation

REQUIRED_COLUMNS = ["transaction_id", "line_number", "sale_ts", "store_id", "product_id",
                    "quantity", "unit_price", "discount_amount", "payment_method"]
OUTPUT_COLUMNS = ["sale_date", *REQUIRED_COLUMNS, "source_file", "source_row"]
FILE_NAME = re.compile(r"^sales/dt=(\d{4}-\d{2}-\d{2})/sales_([A-Z0-9]+)_(\d{8})\.csv$")
PAYMENT_METHODS = {"card", "cash", "mobile"}


@dataclass(frozen=True)
class Rules:
    """Thresholds. In GCP these come from Secret Manager as JSON."""
    max_bad_row_ratio: float = 0.10
    max_quantity: int = 500
    max_file_mb: int = 50

    @classmethod
    def from_json(cls, text):
        return cls(**json.loads(text)) if text else cls()


@dataclass(frozen=True)
class Buckets:
    landing: str
    processed: str
    rejected: str


@dataclass
class Manifest:
    """One audit record per file. Loaded into shopwave_ops.file_audit."""
    source_file: str
    source_generation: str
    processed_at: str
    status: str = "accepted"          # accepted | accepted_with_rejects | rejected
    sale_date: str = None
    store_id: str = None
    rows_in: int = 0
    rows_valid: int = 0
    rows_rejected: int = 0
    net_amount: str = "0"             # control total of the valid rows
    reasons: list = field(default_factory=list)

    def to_json(self):
        record = asdict(self)
        record["reasons"] = "; ".join(self.reasons)
        return json.dumps(record) + "\n"


def locate(name):
    """Work out (sale_date, store_id, key, problem) from an object name.

    The key names every output of this file. Only a correct name gets the store's own
    key, so a badly named file can never overwrite or delete a good file's output.
    """
    label = re.sub(r"[^A-Za-z0-9._-]", "_", name)
    try:
        sale_date = date.fromisoformat(re.match(r"^sales/dt=(\d{4}-\d{2}-\d{2})/", name)[1])
    except (TypeError, ValueError):
        return None, None, f"unparseable/{label}", "bad_file_name"
    match = FILE_NAME.match(name)
    if not match:
        return sale_date, None, f"dt={sale_date}/other_{label}", "bad_file_name"
    if match[1].replace("-", "") != match[3]:
        return sale_date, match[2], f"dt={sale_date}/other_{label}", "file_date_mismatch"
    return sale_date, match[2], f"dt={sale_date}/{match[2]}", None


def manifest_name(name):
    return f"manifests/{locate(name)[2]}.json"


def _decimal(text):
    try:
        value = Decimal(text)
    except (InvalidOperation, TypeError):
        return None
    # Money: a sensible size and at most 2 decimal places. Check the size first,
    # because rounding a huge value raises an error.
    return value if value.is_finite() and abs(value) < 10**9 and value == round(value, 2) else None


def _integer(text):
    return int(text) if text and re.fullmatch(r"[+-]?\d{1,9}", text) else None


def _timestamp(text):
    try:
        value = datetime.fromisoformat(text)
    except (ValueError, TypeError):
        return None
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)


def check_row(row, store_id, sale_date, seen, ref, rules):
    """Return (clean_row, net_amount, reasons). An empty reasons list means the row is valid."""
    if None in row or None in row.values():
        return None, None, ["wrong_column_count"]
    row = {k: v.strip() for k, v in row.items()}
    reasons = []
    ts = _timestamp(row["sale_ts"])
    line, quantity = _integer(row["line_number"]), _integer(row["quantity"])
    price, discount = _decimal(row["unit_price"]), _decimal(row["discount_amount"] or "0")

    if not row["transaction_id"]:
        reasons.append("missing_transaction_id")
    if line is None or line < 1:
        reasons.append("bad_line_number")
    if ts is None:
        reasons.append("bad_timestamp")
    elif ts.date() != sale_date:
        reasons.append("wrong_date")
    if row["store_id"] != store_id:
        reasons.append("wrong_store")
    if row["product_id"] not in ref.prices:
        reasons.append("unknown_product")
    if quantity is None or not 1 <= quantity <= rules.max_quantity:
        reasons.append("bad_quantity")
    if price is None or price < 0:
        reasons.append("bad_price")
    if discount is None or discount < 0:
        reasons.append("bad_discount")
    if row["payment_method"] not in PAYMENT_METHODS:
        reasons.append("bad_payment_method")
    if not reasons and discount > price * quantity:
        reasons.append("discount_exceeds_total")
    if not reasons:
        key = (row["transaction_id"], line)
        if key in seen:
            reasons.append("duplicate_row")
        seen.add(key)
    if reasons:
        return None, None, reasons

    clean = {**{c: row[c] for c in REQUIRED_COLUMNS}, "sale_date": sale_date.isoformat(),
             "sale_ts": ts.strftime("%Y-%m-%d %H:%M:%S+00:00"), "line_number": line,
             "quantity": quantity, "unit_price": f"{price:.2f}", "discount_amount": f"{discount:.2f}"}
    return clean, price * quantity - discount, []


def _write_csv(columns, rows):
    out = io.StringIO()
    writer = csv.DictWriter(out, columns, extrasaction="ignore", lineterminator="\n")
    writer.writeheader()
    writer.writerows(rows)
    return out.getvalue()


def process_file(storage, buckets, name, ref, rules, now=None):
    """Process one landing object. Returns its Manifest, or None if the object is gone."""
    found = storage.read(buckets.landing, name)
    if found is None:
        return None
    content, generation = found
    manifest = Manifest(name, generation, (now or datetime.now(timezone.utc)).isoformat())
    good, bad = [], []

    def reject(reason):
        manifest.status, manifest.rows_valid, manifest.net_amount = "rejected", 0, "0"
        manifest.rows_rejected = manifest.rows_in
        manifest.reasons.append(reason)

    sale_date, manifest.store_id, key, problem = locate(name)
    manifest.sale_date = sale_date.isoformat() if sale_date else None
    if problem:
        reject(problem)
    elif manifest.store_id not in ref.stores:
        reject("unknown_store")
    elif len(content) > rules.max_file_mb * 1024 * 1024:
        reject("file_too_large")
    else:
        _check_content(content, manifest, sale_date, ref, rules, good, bad, reject)

    _route(storage, buckets, key, content, manifest, good, bad)
    return manifest


def _check_content(content, manifest, sale_date, ref, rules, good, bad, reject):
    try:
        text = content.decode("utf-8-sig")   # Excel adds a byte-order mark
        reader = csv.DictReader(io.StringIO(text, newline=""))
        missing = [c for c in REQUIRED_COLUMNS if c not in (reader.fieldnames or [])]
        rows = [] if missing else list(reader)
    except (UnicodeDecodeError, csv.Error):
        return reject("unreadable_file")
    if missing:
        manifest.rows_in = max(0, len(text.splitlines()) - 1)
        return reject("missing_columns:" + ",".join(missing))
    manifest.rows_in = len(rows)
    if not rows:
        return reject("empty_file")

    seen, total, counts = set(), Decimal(0), {}
    for number, row in enumerate(rows, start=2):   # row 1 is the header
        clean, net, reasons = check_row(row, manifest.store_id, sale_date, seen, ref, rules)
        if reasons:
            bad.append({**{c: row.get(c) for c in REQUIRED_COLUMNS},
                        "source_row": number, "reasons": "|".join(reasons)})
            for reason in reasons:
                counts[reason] = counts.get(reason, 0) + 1
        else:
            good.append({**clean, "source_file": manifest.source_file, "source_row": number})
            total += net

    manifest.reasons = [f"{reason}={count}" for reason, count in sorted(counts.items())]
    manifest.rows_valid, manifest.rows_rejected = len(good), len(bad)
    manifest.net_amount = f"{total:.2f}"
    if len(bad) / len(rows) > rules.max_bad_row_ratio:
        reject("too_many_bad_rows")
    elif bad:
        manifest.status = "accepted_with_rejects"


def _route(storage, buckets, key, content, manifest, good, bad):
    # Replace or clear every earlier output of this key, so a corrected upload, or a
    # newly broken one, never leaves old results behind.
    if manifest.status == "rejected":
        storage.delete(buckets.processed, f"sales/{key}.csv")
        storage.write(buckets.rejected, f"files/{key}.csv", content)
    else:
        storage.write(buckets.processed, f"sales/{key}.csv", _write_csv(OUTPUT_COLUMNS, good))
        storage.delete(buckets.rejected, f"files/{key}.csv")
    if bad:
        storage.write(buckets.rejected, f"rows/{key}.csv",
                      _write_csv([*REQUIRED_COLUMNS, "source_row", "reasons"], bad))
    else:
        storage.delete(buckets.rejected, f"rows/{key}.csv")
    # Written last: a manifest means the outputs above are complete.
    storage.write(buckets.processed, f"manifests/{key}.json", manifest.to_json(), "application/json")
