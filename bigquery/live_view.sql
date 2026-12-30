-- Near-real-time view for operations: one row per minute, last 24 hours.
-- It reads the raw stream directly, so a new order shows up within seconds.
CREATE OR REPLACE VIEW shopwave_curated.orders_live AS
WITH events AS (
  SELECT event_id, event_ts, payment_status, quantity * unit_price - COALESCE(discount_amount, 0) AS net_amount
  FROM shopwave_raw.order_events
  WHERE publish_time >= TIMESTAMP_SUB(CURRENT_TIMESTAMP(), INTERVAL 24 HOUR)
    AND event_ts >= TIMESTAMP_SUB(CURRENT_TIMESTAMP(), INTERVAL 24 HOUR)
  QUALIFY ROW_NUMBER() OVER (PARTITION BY event_id ORDER BY publish_time) = 1
),
per_minute AS (
  SELECT
    TIMESTAMP_TRUNC(event_ts, MINUTE) AS minute,
    COUNT(*) AS orders,
    COUNTIF(payment_status = 'failed') AS failed_payments,
    SUM(IF(payment_status = 'paid', net_amount, 0)) AS net_sales
  FROM events
  GROUP BY minute
),
with_baseline AS (
  SELECT
    *,
    -- Average per minute over the previous 30 minutes. Quiet minutes have no row,
    -- so divide the sum by 30 instead of using AVG.
    COALESCE(SUM(orders) OVER (
      ORDER BY UNIX_SECONDS(minute) RANGE BETWEEN 1800 PRECEDING AND 60 PRECEDING
    ), 0) / 30 AS usual_orders
  FROM per_minute
)
SELECT
  minute,
  orders,
  failed_payments,
  SAFE_DIVIDE(failed_payments, orders) AS failure_rate,
  net_sales,
  usual_orders,
  CASE
    WHEN orders >= 10 AND SAFE_DIVIDE(failed_payments, orders) > 0.20 THEN 'PAYMENT FAILURES'
    WHEN orders >= 50 AND orders > 3 * usual_orders THEN 'SPIKE'
    ELSE 'OK'
  END AS status
FROM with_baseline;
