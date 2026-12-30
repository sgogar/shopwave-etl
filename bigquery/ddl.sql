-- Datasets and tables. Safe to run again: nothing is dropped or overwritten.
-- scripts/01_setup.sh runs this file with --location set to your region.

CREATE SCHEMA IF NOT EXISTS shopwave_raw     OPTIONS (description = 'Data as received');
CREATE SCHEMA IF NOT EXISTS shopwave_staging OPTIONS (description = 'Cleaned, typed, deduplicated');
CREATE SCHEMA IF NOT EXISTS shopwave_curated OPTIONS (description = 'Business tables for reporting');
CREATE SCHEMA IF NOT EXISTS shopwave_ops     OPTIONS (description = 'Audit, reconciliation, dead letters');

-- RAW ---------------------------------------------------------------------

CREATE TABLE IF NOT EXISTS shopwave_raw.store_sales (
  sale_date DATE,
  transaction_id STRING,
  line_number INT64,
  sale_ts TIMESTAMP,
  store_id STRING,
  product_id STRING,
  quantity INT64,
  unit_price NUMERIC,
  discount_amount NUMERIC,
  payment_method STRING,
  source_file STRING,
  source_row INT64
)
PARTITION BY sale_date
CLUSTER BY store_id, product_id
OPTIONS (description = 'Validated in-store sales lines, one partition per day');

-- Pub/Sub writes here directly. A message that breaks a type or a NOT NULL below
-- cannot be written, so Pub/Sub sends it to the dead-letter topic.
CREATE TABLE IF NOT EXISTS shopwave_raw.order_events (
  event_id STRING NOT NULL,
  event_ts TIMESTAMP NOT NULL,
  order_id STRING NOT NULL,
  line_number INT64,
  customer_id STRING,
  product_id STRING,
  quantity INT64,
  unit_price NUMERIC,
  discount_amount NUMERIC,
  payment_status STRING,
  subscription_name STRING,
  message_id STRING,
  publish_time TIMESTAMP,
  attributes STRING
)
PARTITION BY DATE(publish_time)
CLUSTER BY event_id
OPTIONS (
  description = 'Online order events, may hold duplicates',
  partition_expiration_days = 60,
  require_partition_filter = TRUE
);

-- STAGING -----------------------------------------------------------------

CREATE TABLE IF NOT EXISTS shopwave_staging.online_orders (
  sale_date DATE,
  event_id STRING,
  event_ts TIMESTAMP,
  order_id STRING,
  line_number INT64,
  customer_id STRING,
  product_id STRING,
  quantity INT64,
  unit_price NUMERIC,
  discount_amount NUMERIC,
  payment_status STRING,
  copies INT64,
  reject_reason STRING
)
PARTITION BY sale_date
OPTIONS (description = 'One row per event. reject_reason is NULL for valid events');

-- CURATED -----------------------------------------------------------------

CREATE TABLE IF NOT EXISTS shopwave_curated.dim_store (
  store_id STRING, store_name STRING, channel STRING, city STRING, region STRING
);

CREATE TABLE IF NOT EXISTS shopwave_curated.dim_product (
  product_id STRING, product_name STRING, category STRING, list_price NUMERIC
);

CREATE TABLE IF NOT EXISTS shopwave_curated.fct_sales (
  sale_date DATE,
  sale_ts TIMESTAMP,
  channel STRING,
  store_id STRING,
  order_id STRING,
  line_number INT64,
  product_id STRING,
  quantity INT64,
  unit_price NUMERIC,
  discount_amount NUMERIC,
  net_amount NUMERIC,
  source_ref STRING
)
PARTITION BY sale_date
CLUSTER BY channel, store_id, product_id
OPTIONS (description = 'One row per sold line, both channels');

CREATE TABLE IF NOT EXISTS shopwave_curated.daily_sales_report (
  sale_date DATE,
  channel STRING,
  store_id STRING,
  store_name STRING,
  region STRING,
  category STRING,
  product_id STRING,
  product_name STRING,
  orders INT64,
  units INT64,
  gross_sales NUMERIC,
  discounts NUMERIC,
  net_sales NUMERIC
)
PARTITION BY sale_date
CLUSTER BY channel, category
OPTIONS (description = 'Dashboard source. Refreshed only after every check passes');

-- OPS ---------------------------------------------------------------------

CREATE TABLE IF NOT EXISTS shopwave_ops.file_audit (
  sale_date DATE,
  source_file STRING,
  source_generation STRING,
  processed_at TIMESTAMP,
  status STRING,
  store_id STRING,
  rows_in INT64,
  rows_valid INT64,
  rows_rejected INT64,
  net_amount NUMERIC,
  reasons STRING
)
PARTITION BY sale_date
OPTIONS (description = 'One row per store file, including rejected files');

CREATE TABLE IF NOT EXISTS shopwave_ops.reconciliation (
  sale_date DATE,
  channel STRING,
  source_rows INT64,
  duplicate_rows INT64,
  rejected_rows INT64,
  unpaid_rows INT64,
  curated_rows INT64,
  row_difference INT64,
  source_net_amount NUMERIC,
  curated_net_amount NUMERIC,
  amount_difference NUMERIC,
  checked_at TIMESTAMP
)
PARTITION BY sale_date
OPTIONS (description = 'source = duplicates + rejected + unpaid + curated, for each day and channel');

CREATE TABLE IF NOT EXISTS shopwave_ops.order_dead_letters (
  subscription_name STRING,
  message_id STRING,
  publish_time TIMESTAMP,
  data STRING,
  attributes STRING
)
PARTITION BY DATE(publish_time)
OPTIONS (description = 'Order messages that BigQuery could not store', partition_expiration_days = 60);
