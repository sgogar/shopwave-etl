"""The whole daily pipeline, end to end, with the real validation code and the real SQL."""
import json
from datetime import date
from decimal import Decimal

import pytest
from warehouse import ROOT, CheckFailed, Warehouse

from shopwave.generator import order_messages, store_files
from shopwave.job import sweep
from shopwave.reference import Reference
from shopwave.storage import LocalStorage
from shopwave.validate import Buckets, Rules

DAY = date(2026, 12, 27)
REF = Reference.load()
BUCKETS = Buckets("landing", "processed", "rejected")
SQL = ["20_stage_online_orders.sql", "30_quality_checks.sql", "40_build_sales.sql",
       "50_reconcile.sql", "60_publish_report.sql"]


class World:
    def __init__(self, root):
        self.root, self.storage, self.warehouse = root, LocalStorage(root), Warehouse()

    def upload(self, files):
        for name, text in files.items():
            self.storage.write("landing", name, text)

    def files(self, prefix):
        return [self.root / "processed" / n for n in self.storage.list("processed", prefix)]

    def run_day(self, day=DAY):
        w = self.warehouse
        sweep(self.storage, BUCKETS, day, REF, Rules())
        w.load("shopwave_ops.file_audit", self.files(f"manifests/dt={day}/"), day, "json")
        w.run("10_check_files.sql", day)
        w.load("shopwave_raw.store_sales", self.files(f"sales/dt={day}/"), day, "csv")
        for name in SQL:
            w.run(name, day)

    def one(self, sql):
        return self.warehouse.query(sql)[0]


@pytest.fixture
def world(tmp_path):
    world = World(tmp_path)
    world.upload(store_files(DAY, REF))
    world.dead = world.warehouse.stream(order_messages(500, REF, DAY, seed=1), "2026-12-28 01:00:00+00")
    return world


def test_full_day_reconciles(world):
    world.run_day()
    # 5 usable store files of 200 rows, plus one duplicate row; one of the 6 files is rejected.
    store = world.one("SELECT source_rows, rejected_rows, curated_rows, row_difference, amount_difference "
                      "FROM shopwave_ops.reconciliation WHERE channel = 'in_store'")
    assert store == (1201, 205, 996, 0, 0)
    online = world.one("SELECT source_rows, duplicate_rows, rejected_rows, unpaid_rows, curated_rows, row_difference, "
                       "amount_difference FROM shopwave_ops.reconciliation WHERE channel = 'online'")
    assert online[5:] == (0, 0)
    assert online[0] + len(world.dead) == 560        # every published message is accounted for
    assert online[1] == 20 and online[2] == 20 and len(world.dead) == 20


def test_report_matches_an_independent_total(world):
    world.run_day()
    expected = Decimal(0)
    for name in world.files("sales/"):
        import csv
        for row in csv.DictReader(open(name)):
            expected += Decimal(row["unit_price"]) * int(row["quantity"]) - Decimal(row["discount_amount"])
    assert world.one("SELECT SUM(net_sales) FROM shopwave_curated.daily_sales_report WHERE channel = 'in_store'")[0] == expected
    assert world.one("SELECT COUNT(DISTINCT store_id), COUNT(DISTINCT channel) FROM shopwave_curated.daily_sales_report") == (6, 2)


def test_running_twice_changes_nothing(world):
    totals = "SELECT COUNT(*), SUM(net_amount) FROM shopwave_curated.fct_sales"
    world.run_day()
    first = world.one(totals)
    world.run_day()
    assert world.one(totals) == first
    assert world.one("SELECT COUNT(*) FROM shopwave_ops.reconciliation") == (2,)


def test_replayed_messages_do_not_change_sales(world):
    world.run_day()
    first = world.one("SELECT COUNT(*), SUM(net_amount) FROM shopwave_curated.fct_sales")
    world.warehouse.stream(order_messages(500, REF, DAY, seed=1), "2026-12-28 05:00:00+00")
    world.run_day()
    assert world.one("SELECT COUNT(*), SUM(net_amount) FROM shopwave_curated.fct_sales") == first


def test_orders_arriving_during_the_run_do_not_break_it(world):
    world.run_day()
    world.warehouse.stream(order_messages(50, REF, DAY, bad=False), "2026-12-28 06:03:00+00")
    world.warehouse.run("50_reconcile.sql", DAY)
    before = world.one("SELECT COUNT(*) FROM shopwave_curated.fct_sales")[0]
    # The next run for the same day has a later cut-off and picks them up.
    for name in SQL:
        world.warehouse.run(name, DAY, cutoff="2026-12-28 09:00:00+00")
    assert world.one("SELECT COUNT(*) FROM shopwave_curated.fct_sales")[0] > before


def test_days_are_independent(world):
    other = date(2026, 12, 26)
    world.run_day()
    before = world.one(f"SELECT COUNT(*) FROM shopwave_curated.fct_sales WHERE sale_date = '{DAY}'")
    world.upload(store_files(other, REF, defects=False))
    world.run_day(other)
    assert world.one(f"SELECT COUNT(*) FROM shopwave_curated.fct_sales WHERE sale_date = '{DAY}'") == before
    assert world.one(f"SELECT curated_rows FROM shopwave_ops.reconciliation WHERE sale_date = '{other}' AND channel = 'in_store'") == (1200,)


def test_gate_1_no_usable_file(tmp_path):
    world = World(tmp_path)
    world.upload({f"sales/dt={DAY}/sales_S01_20261227.csv": "nonsense\n"})
    with pytest.raises(CheckFailed, match="No accepted store file"):
        world.run_day()


def test_gate_2_too_many_invalid_orders_keeps_last_good_report(world):
    world.run_day()
    report = world.one("SELECT SUM(net_sales) FROM shopwave_curated.daily_sales_report")
    bad = [json.loads(m) for m in order_messages(300, REF, DAY, bad=False)]
    world.warehouse.stream([json.dumps({**e, "quantity": 0}).encode() for e in bad], "2026-12-28 02:00:00+00")
    with pytest.raises(CheckFailed, match="More than 20%"):
        world.run_day()
    assert world.one("SELECT SUM(net_sales) FROM shopwave_curated.daily_sales_report") == report


def test_gate_2_partial_load(world):
    world.run_day()
    world.warehouse.db.execute("DELETE FROM shopwave_raw.store_sales WHERE source_row = 5")
    with pytest.raises(CheckFailed, match="do not match the validated files"):
        world.warehouse.run("30_quality_checks.sql", DAY)


@pytest.mark.parametrize("damage", ["DELETE FROM shopwave_curated.fct_sales WHERE source_ref LIKE '%#5'",
                                    "UPDATE shopwave_curated.fct_sales SET net_amount = net_amount + 1 WHERE channel = 'online'"])
def test_gate_3_lost_rows_or_money(world, damage):
    world.run_day()
    world.warehouse.db.execute(damage)
    with pytest.raises(CheckFailed, match="Reconciliation failed"):
        world.warehouse.run("50_reconcile.sql", DAY)


def test_load_schemas_match_the_tables(world):
    types = {"INTEGER": "BIGINT", "NUMERIC": "DECIMAL(38,9)", "STRING": "VARCHAR", "TIMESTAMP": "TIMESTAMP WITH TIME ZONE"}
    for schema, table in (("shopwave_raw", "store_sales"), ("shopwave_ops", "file_audit")):
        fields = json.loads((ROOT / f"dags/schemas/{table}.json").read_text())
        actual = world.warehouse.query("SELECT column_name, data_type FROM information_schema.columns WHERE table_schema = $s "
                                       "AND table_name = $t ORDER BY ordinal_position", s=schema, t=table)
        assert [(f["name"], types.get(f["type"], f["type"])) for f in fields] == actual


def test_live_view_flags_failures(world):
    import sqlglot
    db = world.warehouse.db
    db.execute("DELETE FROM shopwave_raw.order_events")
    db.execute("""INSERT INTO shopwave_raw.order_events (event_id, event_ts, order_id, quantity, unit_price, payment_status, publish_time)
        SELECT 'a' || i, date_trunc('minute', now()) - INTERVAL 10 MINUTE, 'o', 1, 10, 'paid', now() FROM range(12) t(i)
        UNION ALL SELECT 'b' || i, date_trunc('minute', now()) - INTERVAL 5 MINUTE, 'o', 1, 10, IF(i < 6, 'failed', 'paid'), now() FROM range(12) t(i)
        UNION ALL SELECT 'c' || i, date_trunc('minute', now()) - INTERVAL 2 MINUTE, 'o', 1, 10, 'paid', now() FROM range(60) t(i)
        UNION ALL SELECT 'c1', date_trunc('minute', now()) - INTERVAL 2 MINUTE, 'o', 1, 10, 'paid', now()""")
    db.execute(sqlglot.transpile((ROOT / "bigquery/live_view.sql").read_text(), read="bigquery", write="duckdb")[0])
    rows = world.warehouse.query("SELECT orders, failed_payments, status FROM shopwave_curated.orders_live ORDER BY minute")
    assert rows == [(12, 0, "OK"), (12, 6, "PAYMENT FAILURES"), (60, 0, "SPIKE")]
