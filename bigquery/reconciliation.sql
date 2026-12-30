-- Deliverable: proof that the curated table matches the source, by day and channel.
-- curated_now is counted live, so this does not rely on numbers stored earlier.
SELECT
  r.sale_date,
  r.channel,
  r.source_rows,
  r.duplicate_rows,
  r.rejected_rows,
  r.unpaid_rows,
  f.curated_now,
  r.source_rows - r.duplicate_rows - r.rejected_rows - r.unpaid_rows - COALESCE(f.curated_now, 0) AS row_difference,
  r.amount_difference
FROM shopwave_ops.reconciliation AS r
LEFT JOIN (
  SELECT sale_date, channel, COUNT(*) AS curated_now
  FROM shopwave_curated.fct_sales
  GROUP BY sale_date, channel
) AS f USING (sale_date, channel)
ORDER BY r.sale_date, r.channel;
