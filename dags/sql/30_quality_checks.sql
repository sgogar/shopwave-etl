-- Gate 2: data-quality checks. The first failing check stops the DAG,
-- so the dashboard keeps showing the last good data.
ASSERT (
  SELECT COUNT(*) FROM shopwave_raw.store_sales WHERE sale_date = @sales_date
) = (
  SELECT SUM(rows_valid) FROM shopwave_ops.file_audit WHERE sale_date = @sales_date
) AS 'Loaded store rows do not match the validated files';

ASSERT NOT EXISTS (
  SELECT 1
  FROM shopwave_raw.store_sales
  WHERE sale_date = @sales_date
  GROUP BY transaction_id, line_number
  HAVING COUNT(*) > 1
) AS 'Duplicate store sales lines';

ASSERT NOT EXISTS (
  SELECT 1
  FROM shopwave_raw.store_sales AS s
  LEFT JOIN shopwave_curated.dim_store AS d ON d.store_id = s.store_id
  LEFT JOIN shopwave_curated.dim_product AS p ON p.product_id = s.product_id
  WHERE s.sale_date = @sales_date
    AND (d.store_id IS NULL OR p.product_id IS NULL OR s.quantity < 1 OR s.unit_price < 0
      OR s.transaction_id IS NULL OR s.quantity IS NULL OR s.unit_price IS NULL)
) AS 'Store sales with an unknown store or product, or an invalid value';

ASSERT (
  SELECT COALESCE(SAFE_DIVIDE(COUNTIF(reject_reason IS NOT NULL), COUNT(*)), 0) <= 0.20
  FROM shopwave_staging.online_orders
  WHERE sale_date = @sales_date
) AS 'More than 20% of online orders are invalid';
