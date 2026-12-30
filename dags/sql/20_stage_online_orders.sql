-- Online orders for one day: remove duplicate deliveries and mark invalid events.
-- Events can arrive up to 7 days late; run the DAG again for that date to include them.
-- @cutoff is the start of the DAG run. Orders that arrive while the run is going are left
-- out here and in the reconciliation, so both always count the same messages.
BEGIN TRANSACTION;

DELETE FROM shopwave_staging.online_orders WHERE sale_date = @sales_date;

INSERT INTO shopwave_staging.online_orders
  (sale_date, event_id, event_ts, order_id, line_number, customer_id, product_id,
   quantity, unit_price, discount_amount, payment_status, copies, reject_reason)
WITH events AS (
  SELECT
    *,
    ROW_NUMBER() OVER (PARTITION BY event_id ORDER BY publish_time, message_id) AS copy_number,
    COUNT(*) OVER (PARTITION BY event_id) AS copies
  FROM shopwave_raw.order_events
  WHERE publish_time >= TIMESTAMP(@sales_date)
    AND publish_time < TIMESTAMP(DATE_ADD(@sales_date, INTERVAL 8 DAY))
    AND publish_time < @cutoff
    AND DATE(event_ts) = @sales_date
)
SELECT
  @sales_date,
  e.event_id,
  e.event_ts,
  e.order_id,
  COALESCE(e.line_number, 1),
  e.customer_id,
  e.product_id,
  e.quantity,
  e.unit_price,
  COALESCE(e.discount_amount, 0),
  e.payment_status,
  e.copies,
  CASE
    WHEN p.product_id IS NULL THEN 'unknown_product'
    WHEN e.quantity IS NULL OR e.quantity < 1 THEN 'bad_quantity'
    WHEN e.unit_price IS NULL OR e.unit_price < 0 THEN 'bad_price'
    WHEN COALESCE(e.discount_amount, 0) < 0
      OR COALESCE(e.discount_amount, 0) > e.unit_price * e.quantity THEN 'bad_discount'
    WHEN e.payment_status IS NULL OR e.payment_status NOT IN ('paid', 'failed') THEN 'bad_payment_status'
  END
FROM events AS e
LEFT JOIN shopwave_curated.dim_product AS p ON p.product_id = e.product_id
WHERE e.copy_number = 1;

COMMIT TRANSACTION;
