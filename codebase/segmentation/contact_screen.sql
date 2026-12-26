-- Summarize the same per-customer checks used for campaign previews.
SELECT segment, COUNT(*) AS customers,
       SUM(email_opt_in) AS email_opt_ins, SUM(push_opt_in) AS push_opt_ins,
       SUM(email_pass) AS email_pass, SUM(push_pass) AS push_pass,
       SUM(email_pass AND push_pass) AS both_pass,
       SUM(email_pass OR push_pass) AS either_pass
FROM segment_membership JOIN customer_contact_snapshot USING (customer_id)
GROUP BY segment
ORDER BY segment;
