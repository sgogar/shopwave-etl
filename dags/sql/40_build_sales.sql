-- Both channels in one table. Only paid online orders count as sales.
BEGIN TRANSACTION;

DELETE FROM shopwave_curated.fct_sales WHERE sale_date = @sales_date;

INSERT INTO shopwave_curated.fct_sales
  (sale_date, sale_ts, channel, store_id, order_id, line_number, product_id,
   quantity, unit_price, discount_amount, net_amount, source_ref)
SELECT
  sale_date, sale_ts, 'in_store', store_id, transaction_id, line_number, product_id,
  quantity, unit_price, discount_amount, quantity * unit_price - discount_amount,
  CONCAT(source_file, '#', CAST(source_row AS STRING))
FROM shopwave_raw.store_sales
WHERE sale_date = @sales_date
UNION ALL
SELECT
  sale_date, event_ts, 'online', 'WEB', order_id, line_number, product_id,
  quantity, unit_price, discount_amount, quantity * unit_price - discount_amount,
  event_id
FROM shopwave_staging.online_orders
WHERE sale_date = @sales_date AND reject_reason IS NULL AND payment_status = 'paid';

COMMIT TRANSACTION;
