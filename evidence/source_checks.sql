-- Read-only checks from the project audit. A00 uses the supplied sample database.
-- Subsequent checks use the full source snapshot. Profile SQL is in codebase/data.

-- A00 — Read one customer history
SELECT c.customer_id,
       COUNT(*) AS joined_rows,
       COUNT(DISTINCT o.order_id) AS order_attempts,
       COUNT(DISTINCT s.session_id) AS logical_sessions,
       (SELECT COUNT(*) FROM support_tickets t
        WHERE t.customer_id = c.customer_id AND t.resolved_at IS NULL) AS open_tickets
FROM customers c
JOIN orders o USING (customer_id)
JOIN app_sessions s USING (customer_id)
WHERE c.customer_id = 'CU000001'
GROUP BY c.customer_id;

-- A01 — Count distinct records and check known time boundaries
SELECT
    (SELECT COUNT(*) FROM customers) AS customers,
    (SELECT COUNT(*) FROM orders) AS order_attempts,
    (SELECT COUNT(*) FROM order_items) AS order_lines,
    (SELECT COUNT(*) FROM orders JOIN order_items USING (order_id)) AS joined_rows,
    (SELECT COUNT(DISTINCT order_id)
       FROM orders JOIN order_items USING (order_id)) AS joined_distinct_orders,
    (SELECT COUNT(*) FROM app_sessions) AS session_export_rows,
    (SELECT COUNT(DISTINCT session_id) FROM app_sessions) AS logical_sessions,
    (SELECT COUNT(*) FROM app_sessions) -
    (SELECT COUNT(DISTINCT session_id) FROM app_sessions) AS extra_session_rows,
    (SELECT COUNT(*) FROM orders WHERE order_status = 'UNKNOWN_ASOF') AS unknown_orders,
    (SELECT COUNT(*) FROM orders WHERE placed_at >= '2026-01-01 00:00:00') AS late_placements,
    (SELECT COUNT(*) FROM orders WHERE status_updated_at >= '2026-01-01 00:00:00') AS late_status_updates;

-- A02 — Compare candidate audiences and contact exclusions
WITH
clock AS (
    SELECT '2026-01-01 00:00:00' AS cutoff, '2026-01-05 10:00:00' AS lab_start
),
order_counts AS (
    SELECT customer_id, COUNT(*) AS attempts,
           SUM(CASE WHEN order_status = 'DELIVERED' THEN 1 ELSE 0 END) AS delivered_orders,
           MAX(CASE WHEN order_status = 'DELIVERED' THEN placed_at END) AS last_delivered_order,
           SUM(CASE WHEN order_status = 'DELIVERED'
                     AND placed_at >= datetime(cutoff, '-90 days') THEN 1 ELSE 0 END) AS recent_delivered
    FROM orders CROSS JOIN clock
    WHERE placed_at < cutoff
    GROUP BY customer_id
),
session_counts AS (
    SELECT customer_id, COUNT(DISTINCT session_id) AS recent_sessions
    FROM app_sessions CROSS JOIN clock
    WHERE started_at >= datetime(cutoff, '-90 days') AND started_at < cutoff
    GROUP BY customer_id
),
candidate_cohorts AS (
    SELECT 'All registered' AS cohort, customer_id
    FROM customers CROSS JOIN clock WHERE registered_at < cutoff
    UNION ALL
    SELECT 'Inactive buyers', customer_id FROM order_counts CROSS JOIN clock
    WHERE delivered_orders >= 2 AND last_delivered_order < datetime(cutoff, '-90 days')
    UNION ALL
    SELECT 'Regular buyers', customer_id FROM order_counts WHERE recent_delivered >= 3
    UNION ALL
    SELECT 'Browsers with no order attempts', s.customer_id
    FROM session_counts s LEFT JOIN order_counts o USING (customer_id)
    WHERE s.recent_sessions >= 2 AND COALESCE(o.attempts, 0) = 0
),
channels(channel) AS (VALUES ('EMAIL'), ('PUSH')),
checks AS (
    SELECT a.cohort, a.customer_id, ch.channel,
           CASE WHEN cc.status = 'OPTED_IN' THEN 1 ELSE 0 END AS opted_in,
           EXISTS (
               SELECT 1 FROM support_tickets t
               WHERE t.customer_id = a.customer_id AND t.opened_at <= lab_start
                 AND (t.resolved_at IS NULL OR t.resolved_at > lab_start)
           ) AS open_support,
           EXISTS (
               SELECT 1 FROM suppression_list s
               WHERE s.customer_id = a.customer_id AND s.effective_at <= lab_start
                 AND s.channel IN ('ALL', ch.channel)
           ) AS suppressed,
           (SELECT COUNT(*) FROM campaign_deliveries d JOIN message_variants m USING (variant_id)
            WHERE d.customer_id = a.customer_id AND m.channel = ch.channel
              AND d.sent_at >= datetime(lab_start, '-7 days') AND d.sent_at < lab_start
           ) >= 2 AS at_contact_cap
    FROM candidate_cohorts a CROSS JOIN channels ch CROSS JOIN clock
    LEFT JOIN channel_consents cc
      ON cc.customer_id = a.customer_id AND cc.channel = ch.channel AND cc.effective_at <= lab_start
)
SELECT cohort, channel, COUNT(*) AS customers, SUM(opted_in) AS opted_in,
       SUM(opted_in AND open_support) AS opted_in_with_open_support,
       SUM(opted_in AND suppressed) AS opted_in_and_suppressed,
       SUM(opted_in AND at_contact_cap) AS opted_in_at_contact_cap,
       SUM(opted_in AND NOT (open_support OR suppressed OR at_contact_cap)) AS passes_snapshot,
       COUNT(*) - SUM(opted_in AND NOT (open_support OR suppressed OR at_contact_cap)) AS screened_out
FROM checks
GROUP BY cohort, channel
ORDER BY cohort, channel;

-- A03 — Check how audience counts change with the time window
WITH
params AS (
    SELECT '2026-01-01 00:00:00' AS cutoff
),
windows(days) AS (VALUES (60), (90), (120)),
delivered_orders AS (
    SELECT o.customer_id, o.placed_at
    FROM orders o CROSS JOIN params
    WHERE o.order_status = 'DELIVERED' AND o.placed_at < cutoff
      AND o.status_updated_at < cutoff
),
customer_orders AS (
    SELECT c.customer_id, w.days, COUNT(d.placed_at) AS delivered_total,
           MAX(d.placed_at) AS last_delivered_order_placed_at,
           COUNT(CASE WHEN d.placed_at >= datetime(p.cutoff, '-' || w.days || ' days')
                      THEN 1 END) AS delivered_in_window
    FROM customers c CROSS JOIN windows w CROSS JOIN params p
    LEFT JOIN delivered_orders d USING (customer_id)
    WHERE c.registered_at < p.cutoff
    GROUP BY c.customer_id, w.days
)
SELECT days,
       SUM(delivered_total >= 2 AND last_delivered_order_placed_at <
           datetime(cutoff, '-' || days || ' days')) AS inactive_buyers,
       SUM(delivered_in_window >= 3) AS regular_buyers
FROM customer_orders CROSS JOIN params
GROUP BY days
ORDER BY days;

-- A04 — Check whether repeated session IDs disagree
WITH
session_rows AS (
    SELECT session_id, COUNT(*) AS row_count
    FROM app_sessions
    GROUP BY session_id
),
payloads AS (
    SELECT DISTINCT session_id, customer_id, started_at, device_type,
           traffic_source, pages_viewed, product_views, add_to_cart_events,
           duration_seconds
    FROM app_sessions
),
versions AS (
    SELECT session_id, COUNT(*) AS version_count
    FROM payloads
    GROUP BY session_id
)
SELECT COUNT(*) AS repeated_session_ids,
       SUM(row_count - 1) AS extra_rows,
       SUM(version_count > 1) AS repeated_ids_with_conflicting_values
FROM session_rows JOIN versions USING (session_id)
WHERE row_count > 1;

-- A05 — Inspect two customer histories near the cutoff
WITH
clock AS (SELECT '2026-01-01 00:00:00' AS cutoff),
history AS (
    SELECT customer_id, COUNT(*) AS delivered_orders,
           MAX(placed_at) AS last_order_placed_at
    FROM orders CROSS JOIN clock
    WHERE order_status = 'DELIVERED' AND placed_at < cutoff AND status_updated_at < cutoff
    GROUP BY customer_id
),
recency AS (
    SELECT customer_id, delivered_orders, last_order_placed_at,
           (julianday(cutoff) - julianday(last_order_placed_at)) AS days_since_order
    FROM history CROSS JOIN clock
    WHERE delivered_orders >= 2
),
boundary_customers AS (
    SELECT *, ROW_NUMBER() OVER (
        PARTITION BY (days_since_order > 90)
        ORDER BY ABS(days_since_order - 90), customer_id
    ) AS proximity_rank
    FROM recency
)
SELECT b.customer_id, b.delivered_orders, b.last_order_placed_at,
       ROUND(b.days_since_order, 2) AS days_since_order,
       CASE WHEN b.days_since_order > 90 THEN 'INACTIVE' ELSE 'OUTSIDE RULE' END AS rule_90d,
       cc.status AS email_consent
FROM boundary_customers b
LEFT JOIN channel_consents cc ON cc.customer_id = b.customer_id AND cc.channel = 'EMAIL'
WHERE b.proximity_rank = 1
ORDER BY b.days_since_order;

-- A07 — Trace a customer's order items to categories
SELECT o.order_id, o.placed_at, i.order_item_id, i.sku,
       p.product_name, p.category, i.quantity
FROM orders o
JOIN order_items i ON i.order_id = o.order_id
JOIN products p ON p.sku = i.sku
CROSS JOIN (SELECT value AS at_time FROM metadata
            WHERE key = 'feature_cutoff_exclusive') AS cutoff
WHERE o.customer_id = 'CU000001'
  AND o.placed_at < cutoff.at_time
  AND o.order_status = 'DELIVERED'
  AND o.status_updated_at < cutoff.at_time
  AND p.introduced_at < cutoff.at_time
ORDER BY o.placed_at, i.order_item_id;

-- A08 — Measure category coverage and stability
WITH cutoff AS (
    SELECT value AS at_time FROM metadata WHERE key = 'feature_cutoff_exclusive'
),
category_orders AS (
    SELECT DISTINCT o.customer_id, o.order_id, p.category,
           CASE WHEN o.placed_at >= datetime(cutoff.at_time, '-1 year')
                THEN 'recent' ELSE 'earlier' END AS period
    FROM orders o
    JOIN order_items i ON i.order_id = o.order_id
    JOIN products p ON p.sku = i.sku
    CROSS JOIN cutoff
    WHERE o.placed_at >= datetime(cutoff.at_time, '-2 years')
      AND o.placed_at < cutoff.at_time AND o.status_updated_at < cutoff.at_time
      AND o.order_status = 'DELIVERED' AND p.introduced_at < cutoff.at_time
      AND p.category IS NOT NULL
),
category_counts AS (
    SELECT customer_id, category, period, COUNT(*) AS orders_with_category
    FROM category_orders GROUP BY customer_id, category, period
    UNION ALL
    SELECT customer_id, category, 'all', COUNT(*)
    FROM category_orders GROUP BY customer_id, category
),
ranked AS (
    SELECT *, RANK() OVER (
        PARTITION BY customer_id, period ORDER BY orders_with_category DESC
    ) AS category_rank
    FROM category_counts
),
leaders AS (
    SELECT customer_id, period, COUNT(*) AS categories_tied_for_first,
           MIN(category) AS category, MAX(orders_with_category) AS orders_with_category
    FROM ranked WHERE category_rank = 1 GROUP BY customer_id, period
),
comparison AS (
    SELECT e.category AS earlier_category, r.category AS recent_category
    FROM leaders e JOIN leaders r USING (customer_id)
    WHERE e.period = 'earlier' AND r.period = 'recent'
      AND e.categories_tied_for_first = 1 AND r.categories_tied_for_first = 1
      AND e.orders_with_category >= 2 AND r.orders_with_category >= 2
)
SELECT 'Customers with category history' AS metric, COUNT(*) AS customers
FROM leaders WHERE period = 'all'
UNION ALL
SELECT 'Tied for top category', COUNT(*) FROM leaders
WHERE period = 'all' AND categories_tied_for_first > 1
UNION ALL
SELECT 'Unique top category on at least two orders', COUNT(*) FROM leaders
WHERE period = 'all' AND categories_tied_for_first = 1 AND orders_with_category >= 2
UNION ALL
SELECT 'Comparable across both years', COUNT(*) FROM comparison
UNION ALL
SELECT 'Same top category across both years', COUNT(*) FROM comparison
WHERE earlier_category = recent_category;
