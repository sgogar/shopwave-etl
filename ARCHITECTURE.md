# Architecture

```mermaid
flowchart LR
  subgraph Batch
    stores[Store CSV files] --> landing[(Landing bucket)]
    landing -- file arrived --> t1[Pub/Sub] --> api[Cloud Run service<br/>validates the file]
    api --> processed[(Processed bucket)]
    api --> rejected[(Rejected bucket)]
  end
  subgraph Streaming
    web[Online orders] --> t2[Pub/Sub orders topic]
    t2 -- cannot be stored --> dlq[Dead-letter topic]
  end
  subgraph BigQuery
    raw[raw] --> staging[staging] --> curated[curated]
    ops[ops: audit, reconciliation]
  end
  processed --> raw
  t2 --> raw
  dlq --> ops
  composer[Composer DAG, daily] -. runs the steps and checks .-> BigQuery
  curated --> dash[Data Studio dashboard]
```

## How data moves

**Batch.** A store uploads `sales/dt=2026-12-27/sales_S01_20261227.csv`. Cloud Storage announces the
new file on Pub/Sub, which calls the Cloud Run service. The service checks the file and every row
within seconds. Good rows go to the processed bucket and bad rows to the rejected bucket with a
reason. A file with a wrong name, a missing column or more than 10% bad rows is rejected whole.

**Streaming.** Online orders go to a Pub/Sub topic. A BigQuery subscription writes them straight to
`shopwave_raw.order_events`, with no code to run or maintain. A message BigQuery cannot store is
tried 5 times and then moved to the dead-letter topic. The `orders_live` view shows orders and
payment failures per minute.

**Daily.** At 06:00 UTC the Composer DAG combines both channels for the day before:

| Step | What it does |
|---|---|
| `wait_for_files` | Waits up to 2 hours for the first store file |
| `validate_files` | Cloud Run job: checks any file whose arrival message was lost |
| `load_file_audit`, **`check_files`** | Gate 1: at least one store sent a usable file |
| `load_store_sales`, `stage_online_orders` | Loads store rows; removes duplicate orders and marks invalid ones |
| **`quality_checks`** | Gate 2: loaded rows match the files, no duplicates, known stores and products |
| `build_sales` | Writes `fct_sales`, one row per sold line, both channels |
| **`reconcile`** | Gate 3: every source row is accounted for, and the money matches |
| `publish_report` | Refreshes `daily_sales_report`, the dashboard's source |

If a gate fails, the DAG stops and the dashboard keeps its last good data.

## Reconciliation

    source rows = duplicates + rejected + unpaid + curated

For stores, the source count comes from the validator as it reads each file. For online orders it is
counted again from the raw stream. Net sales are compared too, because row counts alone would miss a
wrong amount. Messages in the dead-letter topic never reached BigQuery, so they are not in the online
source count; `shopwave_ops.order_dead_letters` lists them.

## Design choices

- **Any step can run twice.** Each step replaces one day of data, and output names depend only on
  store and date. Pub/Sub can deliver a message more than once, so this is required, not optional.
- **A service and a job from one image.** The service reacts to each file as it arrives. The job runs
  to completion when the DAG asks. Both use the same validation code.
- **A BigQuery subscription instead of a consumer.** Nothing needs to change in the orders before they
  are stored, so there is no reason to run code there. The cost is that business rules are checked
  later, in staging.
- **Composer for the pipeline, Scheduler for simple triggers.** Scheduler only calls the simulator on
  a timer. The daily run needs ordering, retries and gates, which Scheduler does not have.
- **Checks written in SQL.** Each gate is a BigQuery `ASSERT`. Anyone can read it or run it by hand,
  and the error message says what is wrong.
- **One service account per role.** For example, the account that calls the service can do nothing else.
- **Cost control.** Tables are partitioned by day and clustered. The raw stream refuses queries
  without a date filter, each DAG query may scan at most 1 GB, and old files delete themselves.

## Limits

- Dates are in UTC. Real stores would need their own time zones.
- An order more than a day late is included only when the DAG is run again for its day.
- A store that sends nothing does not stop the report. Check `shopwave_ops.file_audit` for who sent files.
- The dead-letter alert will fire during the exercise, because the simulator sends broken messages on purpose.
