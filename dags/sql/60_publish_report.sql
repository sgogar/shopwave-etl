-- The table behind the dashboard. It runs last, only after every gate has passed.
BEGIN TRANSACTION;

DELETE FROM shopwave_curated.daily_sales_report WHERE sale_date = @sales_date;

INSERT INTO shopwave_curated.daily_sales_report
  (sale_date, channel, store_id, store_name, region, category, product_id, product_name,
   orders, units, gross_sales, discounts, net_sales)
SELECT
  f.sale_date,
  f.channel,
  f.store_id,
  s.store_name,
  s.region,
  p.category,
  f.product_id,
  p.product_name,
  COUNT(DISTINCT f.order_id),
  SUM(f.quantity),
  SUM(f.quantity * f.unit_price),
  SUM(f.discount_amount),
  SUM(f.net_amount)
FROM shopwave_curated.fct_sales AS f
JOIN shopwave_curated.dim_store AS s ON s.store_id = f.store_id
JOIN shopwave_curated.dim_product AS p ON p.product_id = f.product_id
WHERE f.sale_date = @sales_date
GROUP BY f.sale_date, f.channel, f.store_id, s.store_name, s.region, p.category, f.product_id, p.product_name;

COMMIT TRANSACTION;
