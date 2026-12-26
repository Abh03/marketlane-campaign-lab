-- Count an order once per category, even when it has several item lines.
CREATE TEMP VIEW customer_category_history AS
WITH cutoff AS (
    SELECT value AS at_time FROM metadata WHERE key = 'feature_cutoff_exclusive'
)
SELECT o.customer_id, p.category, COUNT(DISTINCT o.order_id) AS order_count
FROM segment_membership m JOIN orders o USING (customer_id)
JOIN order_items i ON i.order_id = o.order_id
JOIN products p ON p.sku = i.sku
CROSS JOIN cutoff
WHERE o.placed_at < cutoff.at_time AND o.status_updated_at < cutoff.at_time
  AND o.order_status = 'DELIVERED' AND p.introduced_at < cutoff.at_time
  AND p.category IS NOT NULL
GROUP BY o.customer_id, p.category;
