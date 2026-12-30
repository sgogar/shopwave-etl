"""Load the DAG in real Airflow and check what each task would send. Needs apache-airflow
and apache-airflow-providers-google; skipped when they are not installed."""
import re
import sys
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

pytest.importorskip("airflow.providers.google")
from conftest import ROOT

DAGS = ROOT / "dags"
EXPECTED = ["wait_for_files", "validate_files", "load_file_audit", "check_files", "load_store_sales",
            "stage_online_orders", "quality_checks", "build_sales", "reconcile", "publish_report"]


@pytest.fixture(scope="module")
def dag():
    sys.path.insert(0, str(DAGS))
    import shopwave_daily
    return shopwave_daily.dag


def render(dag, task_id, sales_date=None):
    from airflow.sdk.execution_time import macros
    task = dag.get_task(task_id).prepare_for_execution()
    env = dag.get_template_env()
    env.filters.setdefault("ds", lambda d: d.strftime("%Y-%m-%d"))
    # A manual run in Airflow 3 can have no logical date, so only run_after is given here.
    context = {"params": {"sales_date": sales_date}, "macros": macros,
               "dag_run": SimpleNamespace(run_after=datetime(2027, 1, 1, 6, tzinfo=timezone.utc),
                                          start_date=datetime(2027, 1, 1, 6, 0, 5, 123, tzinfo=timezone.utc))}
    task.render_template_fields(context, env)
    return task


def test_order_and_gates(dag):
    assert sorted(dag.task_ids) == sorted(EXPECTED)
    report = dag.get_task("publish_report")
    upstream = {t.task_id for t in report.get_flat_relatives(upstream=True)}
    assert {"check_files", "quality_checks", "reconcile"} <= upstream and upstream == set(EXPECTED) - {"publish_report"}
    assert dag.get_task("build_sales").upstream_task_ids == {"quality_checks"}
    assert dag.catchup is False and dag.max_active_runs == 1


@pytest.mark.parametrize("given,expected", [(None, "2026-12-31"), ("2026-12-27", "2026-12-27")])
def test_date_reaches_every_task(dag, given, expected):
    assert render(dag, "wait_for_files", given).prefix == f"sales/dt={expected}/"
    args = render(dag, "validate_files", given).overrides["container_overrides"][0]["args"]
    assert args == ["-m", "shopwave.job", "--date", expected]
    load = render(dag, "load_store_sales", given).configuration["load"]
    assert load["destinationTable"]["tableId"] == "store_sales$" + expected.replace("-", "")
    assert load["sourceUris"][0].endswith(f"/sales/dt={expected}/*.csv")
    audit = render(dag, "load_file_audit", given).configuration["load"]
    assert audit["sourceUris"][0].endswith(f"/manifests/dt={expected}/*")
    query = render(dag, "reconcile", given).configuration["query"]
    values = {p["name"]: p["parameterValue"]["value"] for p in query["queryParameters"]}
    assert values == {"sales_date": expected, "cutoff": "2027-01-01 06:00:05+00:00"}
    only_date = render(dag, "publish_report", given).configuration["query"]["queryParameters"]
    assert [p["name"] for p in only_date] == ["sales_date"]


def test_every_task_renders(dag):
    # Airflow opens any templated text that ends in .json or .sql as a file, so render them all.
    for task_id in EXPECTED:
        render(dag, task_id)


def test_sql_is_complete(dag):
    for path in sorted((DAGS / "sql").glob("*.sql")):
        task_id = re.sub(r"^\d+_", "", path.stem)
        assert render(dag, task_id).configuration["query"]["query"].strip() == path.read_text().strip()
