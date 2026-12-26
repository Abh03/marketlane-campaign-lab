-- segment_membership contains the saved group selected for this campaign.
WITH interest AS (
    SELECT m.customer_id,
           COALESCE(MAX(CASE WHEN c.category = :category THEN c.order_count END), 0)
               AS category_orders,
           COALESCE(MAX(CASE WHEN c.category <> :category THEN c.order_count END), 0)
               AS strongest_other_category_orders
    FROM segment_membership m LEFT JOIN customer_category_history c USING (customer_id)
    GROUP BY m.customer_id
)
SELECT customer_id, category_orders, strongest_other_category_orders,
       CASE
           WHEN category_orders < :min_orders THEN 'below_minimum'
           WHEN category_orders = strongest_other_category_orders THEN 'tied'
           WHEN category_orders < strongest_other_category_orders THEN 'other_category_leads'
           ELSE 'passes_interest'
       END AS interest_result
FROM interest
ORDER BY customer_id;
