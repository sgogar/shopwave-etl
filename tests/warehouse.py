"""Run the real BigQuery SQL files on DuckDB, so the pipeline can be tested without GCP.

sqlglot translates the dialect. Two things DuckDB lacks are handled here: ASSERT, and the
BigQuery-only table options. Pub/Sub's type checks are imitated in stream().
"""
import json
import re
from pathlib import Path

import duckdb
import sqlglot

ROOT = Path(__file__).resolve().parents[1]
ASSERT = re.compile(r"^ASSERT\s+(.*)\s+AS\s+'([^']*)'$", re.S)


class CheckFailed(Exception):
    pass


def statements(path):
    text = re.sub(r"--[^\n]*", "", path.read_text())
    return [s.strip() for s in text.split(";") if s.strip()]


class Warehouse:
    def __init__(self):
        self.db = duckdb.connect()
        self.db.execute("SET TimeZone = 'UTC'")
        for statement in statements(ROOT / "bigquery/ddl.sql"):
            for node in sqlglot.parse(statement, read="bigquery"):
                node.set("properties", None)
                self.db.execute(node.sql("duckdb").replace("NUMERIC", "DECIMAL(38, 9)").replace(" DECIMAL,", " DECIMAL(38, 9),"))
        for table in ("dim_store", "dim_product"):
            self.db.execute(f"INSERT INTO shopwave_curated.{table} "
                            f"SELECT * FROM read_csv('{ROOT}/app/shopwave/seeds/{table}.csv', header = true)")

    def query(self, sql, **params):
        return self.db.execute(sql, params or None).fetchall()

    def run(self, file_name, day, cutoff="2026-12-28 06:00:00+00"):
        values = {"sales_date": day, "cutoff": cutoff}
        for statement in statements(ROOT / "dags/sql" / file_name):
            if statement.startswith(("BEGIN", "COMMIT")):
                self.db.execute(statement.replace("TRANSACTION", "").strip())
                continue
            check = ASSERT.match(statement)
            sql = sqlglot.transpile(f"SELECT {check[1]}" if check else statement, read="bigquery", write="duckdb")[0]
            result = self.db.execute(sql, {k: v for k, v in values.items() if f"${k}" in sql} or None)
            if check and result.fetchone()[0] is not True:
                raise CheckFailed(check[2])

    def load(self, table, files, day, kind):
        """What the DAG's load jobs do: replace one day partition from files."""
        name = table.split(".")[1]
        columns = {c["name"]: {"INTEGER": "BIGINT", "NUMERIC": "DECIMAL(38, 9)", "STRING": "VARCHAR",
                               "TIMESTAMP": "TIMESTAMPTZ"}.get(c["type"], c["type"])
                   for c in json.loads((ROOT / f"dags/schemas/{name}.json").read_text())}
        spec = "{" + ", ".join(f"'{k}': '{v}'" for k, v in columns.items()) + "}"
        reader = "read_csv" if kind == "csv" else "read_json"
        extra = ", header = true" if kind == "csv" else ", format = 'newline_delimited'"
        self.db.execute(f"DELETE FROM {table} WHERE sale_date = ?", [day])
        if files:
            self.db.execute(f"INSERT INTO {table} ({', '.join(columns)}) SELECT {', '.join(columns)} "
                            f"FROM {reader}({[str(f) for f in files]}, columns = {spec}{extra})")

    def stream(self, messages, publish_time):
        """Imitate the BigQuery subscription. Returns the messages it could not store."""
        dead = []
        for number, body in enumerate(messages):
            try:
                event = json.loads(body)
                if any(event.get(c) is None for c in ("event_id", "event_ts", "order_id")):
                    raise ValueError("required field is missing")
                if not isinstance(event.get("quantity"), int):
                    raise ValueError("quantity is not an integer")
                names = [*event, "message_id", "publish_time"]
                self.db.execute(f"INSERT INTO shopwave_raw.order_events ({', '.join(names)}) "
                                f"VALUES ({', '.join('?' * len(names))})",
                                [*event.values(), f"{publish_time}-{number}", publish_time])
            except ValueError:
                dead.append(body)
        return dead
