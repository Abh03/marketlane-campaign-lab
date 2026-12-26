CREATE TEMP VIEW customer_contact_snapshot AS
WITH lab AS (
    SELECT value AS start_time FROM metadata WHERE key = 'experiment_start'
),
open_support AS (
    SELECT DISTINCT t.customer_id FROM support_tickets t CROSS JOIN lab
    WHERE t.opened_at <= lab.start_time
      AND (t.resolved_at IS NULL OR t.resolved_at > lab.start_time)
),
blocked_channels AS (
    SELECT s.customer_id,
           MAX(s.channel IN ('ALL', 'EMAIL')) AS blocks_email,
           MAX(s.channel IN ('ALL', 'PUSH')) AS blocks_push
    FROM suppression_list s CROSS JOIN lab
    WHERE s.effective_at <= lab.start_time
    GROUP BY s.customer_id
),
recent_sends AS (
    SELECT d.customer_id,
           SUM(v.channel = 'EMAIL') AS email_count,
           SUM(v.channel = 'PUSH') AS push_count
    FROM campaign_deliveries d JOIN message_variants v USING (variant_id)
    CROSS JOIN lab
    WHERE d.sent_at >= datetime(lab.start_time, '-7 days') AND d.sent_at < lab.start_time
    GROUP BY d.customer_id
),
consent AS (
    SELECT cc.customer_id,
           MAX(cc.channel = 'EMAIL' AND cc.status = 'OPTED_IN') AS email_opt_in,
           MAX(cc.channel = 'PUSH' AND cc.status = 'OPTED_IN') AS push_opt_in
    FROM channel_consents cc CROSS JOIN lab
    WHERE cc.effective_at <= lab.start_time
    GROUP BY cc.customer_id
)
SELECT m.customer_id,
       COALESCE(c.email_opt_in, 0) AS email_opt_in,
       COALESCE(c.push_opt_in, 0) AS push_opt_in,
       t.customer_id IS NOT NULL AS open_support,
       COALESCE(b.blocks_email, 0) AS email_suppressed,
       COALESCE(r.email_count, 0) >= 2 AS email_capped,
       COALESCE(c.email_opt_in, 0) AND t.customer_id IS NULL
            AND COALESCE(b.blocks_email, 0) = 0 AND COALESCE(r.email_count, 0) < 2 AS email_pass,
       COALESCE(c.push_opt_in, 0) AND t.customer_id IS NULL
            AND COALESCE(b.blocks_push, 0) = 0 AND COALESCE(r.push_count, 0) < 2 AS push_pass
FROM segment_membership m
LEFT JOIN consent c USING (customer_id)
LEFT JOIN open_support t USING (customer_id)
LEFT JOIN blocked_channels b USING (customer_id)
LEFT JOIN recent_sends r USING (customer_id);
