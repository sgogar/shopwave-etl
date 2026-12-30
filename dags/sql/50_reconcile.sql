-- Account for every source row: source = duplicates + rejected + unpaid + curated.
BEGIN TRANSACTION;

DELETE FROM shopwave_ops.reconciliation WHERE sale_date = @sales_date;

INSERT INTO shopwave_ops.reconciliation
  (sale_date, channel, source_rows, duplicate_rows, rejected_rows, unpaid_rows, curated_rows,
   row_difference, source_net_amount, curated_net_amount, amount_difference, checked_at)
WITH source AS (
  -- In store: counted by the validator while it read each file.
  SELECT
    'in_store' AS channel,
    COALESCE(SUM(rows_in), 0) AS source_rows,
    0 AS duplicate_rows,
    COALESCE(SUM(rows_rejected), 0) AS rejected_rows,
    0 AS unpaid_rows,
    COALESCE(SUM(net_amount), 0) AS net_amount
  FROM shopwave_ops.file_audit
  WHERE sale_date = @sales_date
  UNION ALL
  -- Online: source_rows is counted again from the raw stream, not from staging.
  SELECT
    'online',
    (
      SELECT COUNT(*)
      FROM shopwave_raw.order_events
      WHERE publish_time >= TIMESTAMP(@sales_date)
        AND publish_time < TIMESTAMP(DATE_ADD(@sales_date, INTERVAL 8 DAY))
        AND publish_time < @cutoff
        AND DATE(event_ts) = @sales_date
    ),
    COALESCE(SUM(copies - 1), 0),
    COUNTIF(reject_reason IS NOT NULL),
    COUNTIF(reject_reason IS NULL AND payment_status = 'failed'),
    COALESCE(SUM(IF(reject_reason IS NULL AND payment_status = 'paid',
                    quantity * unit_price - discount_amount, 0)), 0)
  FROM shopwave_staging.online_orders
  WHERE sale_date = @sales_date
),
curated AS (
  SELECT channel, COUNT(*) AS curated_rows, SUM(net_amount) AS net_amount
  FROM shopwave_curated.fct_sales
  WHERE sale_date = @sales_date
  GROUP BY channel
)
SELECT
  @sales_date,
  s.channel,
  s.source_rows,
  s.duplicate_rows,
  s.rejected_rows,
  s.unpaid_rows,
  COALESCE(c.curated_rows, 0),
  s.source_rows - s.duplicate_rows - s.rejected_rows - s.unpaid_rows - COALESCE(c.curated_rows, 0),
  s.net_amount,
  COALESCE(c.net_amount, 0),
  s.net_amount - COALESCE(c.net_amount, 0),
  CURRENT_TIMESTAMP()
FROM source AS s
LEFT JOIN curated AS c ON c.channel = s.channel;

COMMIT TRANSACTION;

-- Gate 3: the report is not refreshed unless rows and money both match.
ASSERT (
  SELECT COUNT(*) = 2 AND LOGICAL_AND(row_difference = 0 AND amount_difference = 0)
  FROM shopwave_ops.reconciliation
  WHERE sale_date = @sales_date
) AS 'Reconciliation failed: see shopwave_ops.reconciliation';
