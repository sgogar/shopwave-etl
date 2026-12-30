-- Gate 1: stop before loading anything if no store sent a usable file.
ASSERT (
  SELECT COUNT(*) > 0
  FROM shopwave_ops.file_audit
  WHERE sale_date = @sales_date AND status != 'rejected'
) AS 'No accepted store file for this date';
