-- One row per customer registered before the official feature cutoff.
WITH cutoff AS (
    SELECT value AS at_time
    FROM metadata
    WHERE key = 'feature_cutoff_exclusive'
),
orders_as_of AS (
    SELECT o.customer_id, o.placed_at,
           CASE
               WHEN o.status_updated_at < cutoff.at_time
               THEN COALESCE(o.order_status, 'UNKNOWN_ASOF')
               ELSE 'UNKNOWN_ASOF'
           END AS status_as_of
    FROM orders o CROSS JOIN cutoff
    WHERE o.placed_at < cutoff.at_time
),
order_summary AS (
    SELECT customer_id,
           COUNT(*) AS order_attempts,
           COUNT(CASE WHEN status_as_of = 'DELIVERED' THEN 1 END) AS delivered_orders,
           COUNT(CASE WHEN status_as_of = 'DELIVERED'
                        AND placed_at >= datetime(cutoff.at_time, '-90 days')
                      THEN 1 END) AS delivered_orders_90d,
           COUNT(CASE WHEN status_as_of = 'UNKNOWN_ASOF' THEN 1 END) AS unknown_status_orders,
           MAX(CASE WHEN status_as_of = 'DELIVERED'
                    THEN placed_at END) AS last_delivered_order_placed_at
    FROM orders_as_of CROSS JOIN cutoff
    GROUP BY customer_id
),
session_summary AS (
    SELECT s.customer_id,
           COUNT(DISTINCT s.session_id) AS sessions,
           COUNT(DISTINCT CASE WHEN s.started_at >= datetime(cutoff.at_time, '-90 days')
                               THEN s.session_id END) AS sessions_90d
    FROM app_sessions s CROSS JOIN cutoff
    WHERE s.started_at < cutoff.at_time
    GROUP BY s.customer_id
)
SELECT c.customer_id, c.registered_at,
       COALESCE(o.order_attempts, 0) AS order_attempts,
       COALESCE(o.delivered_orders, 0) AS delivered_orders,
       COALESCE(o.delivered_orders_90d, 0) AS delivered_orders_90d,
       COALESCE(o.unknown_status_orders, 0) AS unknown_status_orders,
       o.last_delivered_order_placed_at,
       ROUND(julianday(cutoff.at_time) - julianday(o.last_delivered_order_placed_at), 2)
           AS days_since_last_delivered_order,
       COALESCE(s.sessions, 0) AS sessions,
       COALESCE(s.sessions_90d, 0) AS sessions_90d
FROM customers c CROSS JOIN cutoff
LEFT JOIN order_summary o ON o.customer_id = c.customer_id
LEFT JOIN session_summary s ON s.customer_id = c.customer_id
WHERE c.registered_at < cutoff.at_time
ORDER BY c.customer_id;
