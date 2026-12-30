# ShopWave ETL on Google Cloud

Daily store files and live online orders, checked and combined into one trusted sales report.
How it works and why is in [ARCHITECTURE.md](ARCHITECTURE.md).

## Cost

Composer is the only expensive part. In Google's own pricing example an environment uses 12 units
at $0.06 per hour, so about **$0.72 an hour, or $17 a day**, whether or not a DAG is running.
Everything else here is small enough to cost cents, or nothing within the free tiers.

New Google Cloud customers get $300 of credit for 90 days, which should cover this exercise.
Plan to create Composer, finish the demo and take screenshots on the same day, then delete it.

## Run it

You need the Google Cloud CLI, Python 3 and a billing account. Docker is not needed; the image is
built in the cloud.

1. Install the CLI and sign in. A browser window opens for your Google account.

   ```bash
   brew install --cask gcloud-cli
   ```

   ```bash
   gcloud auth login
   ```

2. If you have never used Google Cloud, start the free trial at
   <https://console.cloud.google.com/freetrial>. Then find your billing account id:

   ```bash
   gcloud billing accounts list
   ```

3. Copy the settings file and fill in `PROJECT_ID` (and `ALERT_EMAIL` if you want alerts).

   ```bash
   cp settings.env.example settings.env
   ```

4. Create the project, connect billing and set a budget alert.

   ```bash
   scripts/00_project.sh YOUR_BILLING_ACCOUNT_ID
   ```

5. Build everything except Composer.

   ```bash
   scripts/01_setup.sh
   ```

6. Create Composer (about 25 minutes). **The hourly cost starts here.**

   ```bash
   scripts/02_composer.sh
   ```

7. Send three days of data through both paths and run the DAG for each day.

   ```bash
   scripts/03_demo.sh
   ```

8. Show the evidence for each deliverable, and the link that creates the dashboard.

   ```bash
   scripts/04_verify.sh
   ```

9. Take your screenshots, then delete Composer.

   ```bash
   scripts/99_cleanup.sh composer
   ```

10. When you no longer need any of it, delete the whole project.

    ```bash
    scripts/99_cleanup.sh project
    ```

Every script except cleanup can be run again safely. If one stops halfway, fix the cause and rerun it.

## Dashboard

Google renamed Looker Studio to Data Studio; it is the same product. Open the link that
`04_verify.sh` prints and sign in with the same Google account. It connects to
`shopwave_curated.daily_sales_report`. Suggested page:

| Chart | Dimension | Metric |
|---|---|---|
| Scorecards | none | net_sales, units |
| Time series | sale_date, split by channel | net_sales |
| Bar | store_name | net_sales |
| Bar | category | net_sales |
| Table | product_name | units, net_sales |

Add a date-range control and a channel filter. For the live page, add `shopwave_curated.orders_live`
as a second source: a time series of `orders` and `failed_payments` by `minute`, and a table of the
rows where `status` is not `OK`.

`orders` counts orders per product line, so do not add it up across products: an order with two
products would count twice. Use it per product, or count orders from `fct_sales`.

## Deliverables

| Deliverable | Where to see it |
|---|---|
| Batch pipeline triggered by file arrival | Upload a file to the landing bucket; the `shopwave-api` log shows it checked within seconds |
| Composer DAG that runs green | Airflow, DAG `shopwave_daily`, Grid view (screenshot) |
| Streaming path with a dead-letter topic | `04_verify.sh`, part 3 |
| Curated table matches the source counts | [bigquery/reconciliation.sql](bigquery/reconciliation.sql): `row_difference` is 0 on every line |
| Dashboard screenshot | Data Studio |
| Architecture explanation | [ARCHITECTURE.md](ARCHITECTURE.md) |
| Cleanup | `99_cleanup.sh` ends by listing what is left |

## Things to try

- **Break a file.** Upload a CSV with a missing column. It goes to the rejected bucket, and the
  report still publishes for the other stores. Upload a corrected file under the same name and run
  the DAG again for that day.
- **Replay the stream.** `scripts/05_replay.sh` delivers old orders again. Run the DAG again: totals
  do not move, because duplicates are removed.
- **Make a check fail.** Delete some rows from `shopwave_raw.store_sales`, then clear only the
  `quality_checks` task in Airflow. The DAG stops there and the dashboard keeps its last good data.
- **Change a threshold.** Add a new version of the `shopwave-validation-config` secret and run
  `01_setup.sh` again.

## Test without Google Cloud

The tests run the real validation code and the real SQL, using DuckDB in place of BigQuery.

```bash
python3 -m venv .venv && .venv/bin/pip install -r tests/requirements.txt && .venv/bin/python -m pytest tests
```

`tests/test_dag.py` also needs `apache-airflow==3.3.1` and `apache-airflow-providers-google==23.0.0`
on Python 3.12, and is skipped without them.
