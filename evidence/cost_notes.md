# Measurements and cost projections

Editable estimate, checked 26 December 2026. USD is kept as the source currency. Actual invoice or account cash spend, current entitlements, taxes and any INR conversion remain pending. No 100-message or 50,000-message workload was sent.

## Measured work

- Local simulation replay and evaluation took a median 0.344 seconds for 750 outcomes and 0.205 seconds for 1,062 outcomes, over three repeats each. These intervals cover local computation and source reads. Startup, persistence, tunnel, egress and hardware are outside this timing.
- Twenty-four guided HTTP questions averaged 87.34 ms and used zero model calls. The timed range was 41.4 to 269.0 ms. The matched archived historical question took 4.32 s end to end with Codex and 0.45 s with Groq and returned the same saved count. The small matched sample supports a latency comparison. It does not establish a production throughput or a price comparison.
- Model requests, status, latency and reported tokens are listed in `model_usage.csv`. Question-level rows and attempt-level rows can overlap. Use attempt rows for provider totals. Provider tokens that were not reported and unknown cash spend are left blank. Codex subscription allocation is pending a billing check.
- Supabase persistence and role denial were observed against the actual project. The evidence export included a read-only hosted query. Total data requests, billed storage and egress have not been reconciled with the account dashboard.
- The Gmail personal rehearsal recorded two acceptances, two catalog visitors and one opt-out. The live classmate count is zero. The rehearsal does not measure classmate send rates, cash or a production fan-out.

## Thirty-day classroom workload projection

| Component | Quantity | Projection and assumption |
| --- | --- | --- |
| Local simulator | 10 campaigns × 5,000 = 50,000 modeled outcomes | Approximately 10–23 seconds of sequential local compute using the two observed median rates and linear scaling. Source joins and DB writes may scale differently. |
| Guided questions | 500 questions | About 44 seconds of sequential response time at the measured mean, with zero model calls. |
| Typed questions alternative | 500 typed questions | If 25% use two calls and 75% one call, 625 calls. Applying the archived Codex four-case mean of 6.26 s gives roughly 52 minutes of sequential response time. Cost requires actual token rates or a subscription allocation. |
| Classmate email | 100 real attempts over one month | Assume 20 opted-in recipients, five contacts per recipient across separate campaigns, and a schedule respecting consent, opt-outs and contact caps. This is a quota projection. It has not been executed. The listed Resend Free allowance is 3,000 per month and 100 per day, subject to plan and sender eligibility. |
| Hosted synthetic data | One scoped PostgreSQL project | Supabase lists a $0 free plan, 500 MB database allowance and an inactivity pause. Actual account usage, egress and eligibility still need checking. |

## Separate production estimate

For **50,000 actual messages in one month**, the Resend public pricing page lists its 50,000-email Pro tier at approximately USD 20 per month. This is a pricing scenario for eligible traffic and limits. Verify the correct plan for the chosen channel and marketing message type. Include domain, authentication, taxes, operational cost and any overage separately. The personal Gmail rehearsal is a functional alternative for a tiny test. It does not supply the same delivery webhook and production plan evidence. No subscription, provider or plan change was made for this draft.

Official prices and limits were checked on [Supabase pricing](https://supabase.com/pricing), [Resend pricing](https://resend.com/pricing) and [Cloudflare Quick Tunnels](https://developers.cloudflare.com/tunnel/get-started/quick-tunnels/). Quick Tunnels were used only for a temporary recipient rehearsal. Recheck these sources and actual account statements before submission.
