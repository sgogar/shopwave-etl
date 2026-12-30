import csv
import io
import json
from datetime import date

import pytest

from shopwave.generator import store_files
from shopwave.job import sweep
from shopwave.reference import Reference
from shopwave.storage import LocalStorage
from shopwave.validate import Buckets, Rules, process_file

DAY = date(2026, 12, 27)
REF = Reference.load()
BUCKETS = Buckets("landing", "processed", "rejected")
NAME = "sales/dt=2026-12-27/sales_S01_20261227.csv"
GOOD = store_files(DAY, REF, 50, defects=False)[NAME]


@pytest.fixture
def storage(tmp_path):
    return LocalStorage(tmp_path)


def put(storage, text, name=NAME):
    storage.write("landing", name, text)
    return process_file(storage, BUCKETS, name, REF, Rules())


def edit(text, row, column, value):
    rows = list(csv.DictReader(io.StringIO(text)))
    rows[row][column] = value
    out = io.StringIO()
    writer = csv.DictWriter(out, rows[0].keys(), lineterminator="\n")
    writer.writeheader()
    writer.writerows(rows)
    return out.getvalue()


def test_good_file(storage):
    m = put(storage, GOOD)
    assert (m.status, m.rows_in, m.rows_valid, m.rows_rejected) == ("accepted", 50, 50, 0)
    assert "sales/dt=2026-12-27/S01.csv" in storage.list("processed", "sales/")
    assert storage.list("rejected", "") == {}


@pytest.mark.parametrize("column,value,reason", [
    ("quantity", "-2", "bad_quantity"), ("quantity", "1.5", "bad_quantity"), ("quantity", "", "bad_quantity"),
    ("product_id", "P999", "unknown_product"), ("unit_price", "abc", "bad_price"),
    ("unit_price", "NaN", "bad_price"), ("unit_price", "1.999", "bad_price"), ("unit_price", "1e30", "bad_price"),
    ("sale_ts", "2026-12-20T10:00:00", "wrong_date"), ("sale_ts", "yesterday", "bad_timestamp"),
    ("store_id", "S02", "wrong_store"), ("transaction_id", " ", "missing_transaction_id"),
    ("discount_amount", "99999", "discount_exceeds_total"), ("payment_method", "cheque", "bad_payment_method"),
])
def test_bad_row_is_set_aside(storage, column, value, reason):
    m = put(storage, edit(GOOD, 5, column, value))
    assert (m.status, m.rows_valid, m.rows_rejected) == ("accepted_with_rejects", 49, 1)
    row = next(csv.DictReader(io.StringIO(storage.read("rejected", "rows/dt=2026-12-27/S01.csv")[0].decode())))
    assert reason in row["reasons"] and row["source_row"] == "7"


def test_duplicate_row(storage):
    m = put(storage, GOOD + GOOD.splitlines()[1] + "\n")
    assert (m.rows_in, m.rows_valid, m.rows_rejected) == (51, 50, 1)
    assert m.reasons == ["duplicate_row=1"]


@pytest.mark.parametrize("text,reason", [
    ("", "missing_columns"), (GOOD.splitlines()[0] + "\n", "empty_file"),
    (GOOD.replace("unit_price", "price"), "missing_columns:unit_price"),
    (GOOD.replace(",", ";"), "missing_columns"), (b"\xff\xfe\x00bad", "unreadable_file"),
    (GOOD.replace(",card", ",cheque"), "too_many_bad_rows"),
])
def test_bad_file_is_rejected(storage, text, reason):
    m = put(storage, text)
    assert m.status == "rejected" and any(reason in r for r in m.reasons)
    assert m.rows_valid == 0 and m.rows_rejected == m.rows_in and m.net_amount == "0"
    assert storage.list("processed", "sales/") == {}
    assert "files/dt=2026-12-27/S01.csv" in storage.list("rejected", "files/")


def test_excel_byte_order_mark(storage):
    assert put(storage, "\ufeff" + GOOD).status == "accepted"


@pytest.mark.parametrize("name,reason", [
    ("sales/dt=2026-12-27/sales_S01_20261226.csv", "file_date_mismatch"),
    ("sales/dt=2026-12-27/report final.csv", "bad_file_name"),
    ("sales/dt=2026-13-99/sales_S01_20261399.csv", "bad_file_name"),
    ("hello.txt", "bad_file_name"),
    ("sales/dt=2026-12-27/sales_S99_20261227.csv", "unknown_store"),
])
def test_badly_named_file_never_touches_a_good_one(storage, name, reason):
    put(storage, GOOD)
    before = storage.list("processed", "sales/")
    m = put(storage, GOOD, name)
    assert m.status == "rejected" and m.reasons == [reason]
    assert storage.list("processed", "sales/") == before


def test_corrected_upload_replaces_rejected_one_and_back(storage):
    put(storage, GOOD.replace("unit_price", "price"))
    assert put(storage, GOOD).status == "accepted"
    assert storage.list("rejected", "") == {}
    put(storage, "")
    assert storage.list("processed", "sales/") == {}


def test_processing_twice_gives_the_same_files(storage):
    put(storage, GOOD)
    first = storage.list("processed", "sales/")
    put(storage, GOOD)
    assert storage.list("processed", "sales/") == first


def test_missing_file(storage):
    assert process_file(storage, BUCKETS, NAME, REF, Rules()) is None


def test_sweep_only_processes_new_or_changed_files(storage):
    for name, text in store_files(DAY, REF).items():
        storage.write("landing", name, text)
    storage.write("landing", "sales/dt=2026-12-27/notes.txt", "hi")
    first = sweep(storage, BUCKETS, DAY, REF, Rules())
    assert first == {"already_done": 0, "accepted": 4, "accepted_with_rejects": 1, "rejected": 2}
    assert sweep(storage, BUCKETS, DAY, REF, Rules()) == {"already_done": 7}
    storage.write("landing", NAME, GOOD)
    assert sweep(storage, BUCKETS, DAY, REF, Rules()) == {"already_done": 6, "accepted": 1}


def test_rules_from_secret(storage):
    rules = Rules.from_json(json.dumps({"max_bad_row_ratio": 0}))
    storage.write("landing", NAME, edit(GOOD, 1, "quantity", "0"))
    assert process_file(storage, BUCKETS, NAME, REF, rules).status == "rejected"
