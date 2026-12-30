"""ShopWave daily batch pipeline.

wait for files -> validate -> load audit -> GATE 1 -> load sales, stage online orders
-> GATE 2 (data quality) -> build sales -> GATE 3 (reconciliation) -> publish report

Every step replaces its own day of data, so any task or the whole run can be repeated safely.
To run one specific day, trigger the DAG with {"sales_date": "2026-12-27"}.
"""
import json
import os
from datetime import timedelta
from pathlib import Path

import pendulum
from airflow.providers.google.cloud.operators.bigquery import BigQueryInsertJobOperator
from airflow.providers.google.cloud.operators.cloud_run import CloudRunExecuteJobOperator
from airflow.providers.google.cloud.sensors.gcs import GCSObjectsWithPrefixExistenceSensor
from airflow.sdk import DAG, Param

PROJECT = os.environ.get("SHOPWAVE_PROJECT", "local-test")
REGION = os.environ.get("SHOPWAVE_REGION", "us-central1")
LANDING = os.environ.get("SHOPWAVE_LANDING", "local-landing")
PROCESSED = os.environ.get("SHOPWAVE_PROCESSED", "local-processed")
HERE = Path(__file__).parent

# Default: the day before the run. run_after is set for scheduled and manual runs alike.
SALES_DATE = "{{ params.sales_date or macros.ds_add(dag_run.run_after | ds, -1) }}"
SALES_DATE_NODASH = "{{ (params.sales_date or macros.ds_add(dag_run.run_after | ds, -1)) | replace('-', '') }}"
# Values the SQL files can use, as BigQuery query parameters.
SQL_PARAMETERS = {
    "sales_date": ("DATE", SALES_DATE),
    "cutoff": ("TIMESTAMP", "{{ dag_run.start_date.strftime('%Y-%m-%d %H:%M:%S+00:00') }}"),
}


def log_failure(context):
    """One clear line in Cloud Logging. The Cloud Monitoring alert sends the email."""
    print(json.dumps({"severity": "ERROR", "message": "shopwave_daily task failed",
                      "task": context["task_instance"].task_id, "error": str(context.get("exception"))}))


def load(task_id, table, source, source_format, **options):
    """Load files into one day partition, replacing what was there."""
    return BigQueryInsertJobOperator(
        task_id=task_id,
        configuration={"load": {
            "sourceUris": [f"gs://{PROCESSED}/{source}"],
            "destinationTable": {"projectId": PROJECT, "datasetId": table[0],
                                 "tableId": f"{table[1]}${SALES_DATE_NODASH}"},
            "sourceFormat": source_format,
            "schema": {"fields": json.loads((HERE / "schemas" / f"{table[1]}.json").read_text())},
            "timePartitioning": {"type": "DAY", "field": "sale_date"},
            "writeDisposition": "WRITE_TRUNCATE",
            "createDisposition": "CREATE_NEVER",
            **options,
        }},
    )


def run_sql(file_name):
    """Run a file from the sql folder. The task is named after the file, without its number."""
    text = (HERE / "sql" / file_name).read_text()
    return BigQueryInsertJobOperator(
        task_id=file_name.removesuffix(".sql").split("_", 1)[1],
        configuration={"query": {
            "query": "{% include 'sql/" + file_name + "' %}",
            "useLegacySql": False,
            "queryParameters": [{"name": name, "parameterType": {"type": kind}, "parameterValue": {"value": value}}
                                for name, (kind, value) in SQL_PARAMETERS.items() if f"@{name}" in text],
            # Cost guard: a query that would scan more than 1 GB fails instead of running.
            "maximumBytesBilled": str(10**9),
        }},
    )


with DAG(
    dag_id="shopwave_daily",
    description="Daily sales: files and online orders to the curated report",
    schedule="0 6 * * *",
    start_date=pendulum.datetime(2026, 1, 1, tz="UTC"),
    catchup=False,
    max_active_runs=1,
    is_paused_upon_creation=False,
    params={"sales_date": Param(None, type=["null", "string"], format="date",
                                description="Day to process. Empty means yesterday (UTC).")},
    default_args={
        "retries": 2,
        "retry_delay": timedelta(minutes=2),
        "retry_exponential_backoff": True,
        "execution_timeout": timedelta(minutes=30),
        "on_failure_callback": log_failure,
        "project_id": PROJECT,
        "location": REGION,
    },
    tags=["shopwave"],
    doc_md=__doc__,
) as dag:
    wait_for_files = GCSObjectsWithPrefixExistenceSensor(
        task_id="wait_for_files",
        bucket=LANDING,
        prefix=f"sales/dt={SALES_DATE}/",
        poke_interval=60,
        timeout=2 * 60 * 60,
        execution_timeout=timedelta(hours=3),
        deferrable=True,   # frees the worker while waiting
        retries=0,
    )

    validate_files = CloudRunExecuteJobOperator(
        task_id="validate_files",
        region=REGION,
        job_name="shopwave-validate",
        overrides={"container_overrides": [{"args": ["-m", "shopwave.job", "--date", SALES_DATE]}]},
    )

    load_file_audit = load("load_file_audit", ("shopwave_ops", "file_audit"),
                           # Not "*.json": Airflow would take text ending in .json for a template file.
                           f"manifests/dt={SALES_DATE}/*", "NEWLINE_DELIMITED_JSON")
    load_store_sales = load("load_store_sales", ("shopwave_raw", "store_sales"),
                            f"sales/dt={SALES_DATE}/*.csv", "CSV", skipLeadingRows=1,
                            clustering={"fields": ["store_id", "product_id"]})

    check_files = run_sql("10_check_files.sql")
    stage_online_orders = run_sql("20_stage_online_orders.sql")
    quality_checks = run_sql("30_quality_checks.sql")
    build_sales = run_sql("40_build_sales.sql")
    reconcile = run_sql("50_reconcile.sql")
    publish_report = run_sql("60_publish_report.sql")

    wait_for_files >> validate_files >> load_file_audit >> check_files
    check_files >> [load_store_sales, stage_online_orders] >> quality_checks
    quality_checks >> build_sales >> reconcile >> publish_report
