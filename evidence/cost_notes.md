# Measurements and cost projections

Peer-review draft, verified 26 December 2026. USD is the source currency. Public rates and recorded usage were checked. Actual charges, subscription allocation and project entitlements need account evidence. The 100-message classroom workload and 50,000-message production workload are projections.

## Measured work

- Local simulation replay and evaluation took a median 0.344 seconds for 750 outcomes and 0.205 seconds for 1,062 outcomes, over three repeats each. These intervals cover local computation and source reads. Startup, persistence, tunnel, egress and hardware are outside this timing.
- Twenty-four guided HTTP questions averaged 87.34 ms and used zero model calls. The timed range was 41.4 to 269.0 ms. The matched archived historical question took 4.32 s end to end with Codex and 0.45 s with Groq and returned the same saved count. The small matched sample supports a latency comparison. It does not establish a production throughput or a price comparison.
- The local ledger contains 20 model attempts. Codex recorded 14 completions and four failures across Luna and Sol. Groq recorded two completions with 1,000 input tokens and 127 output tokens. At Groq's published uncached rates of $0.17 per million input tokens and $0.36 per million output tokens, those two completions amount to **$0.000216 in gross usage**. This figure excludes account credits, charges and any activity outside the exported ledger. Question traces can overlap the ledger. [Groq model rates](https://console.groq.com/docs/model/openai/gpt-oss-20b)
- Supabase's verified synthetic schema occupied 475,136 bytes for its tables and indexes. The database reported 11,925,171 bytes overall. These are SQL measurements. The provider's billable storage, egress and plan still need confirmation from the account dashboard. [Supabase pricing](https://supabase.com/pricing)
- The Gmail personal rehearsal recorded two acceptances, two catalog visitors and one opt-out. The live classmate count is zero. The rehearsal does not measure classmate send rates, cash or a production fan-out.

## Thirty-day classroom workload projection

| Component | Quantity | Projection and assumption |
| --- | --- | --- |
| Local simulator | 10 campaigns × 5,000 = 50,000 modeled outcomes | Approximately 10–23 seconds of sequential local compute using the two observed median rates and linear scaling. Source joins and DB writes may scale differently. |
| Guided questions | 500 questions | About 44 seconds of sequential response time at the measured mean, with zero model calls. |
| Typed questions with Codex Luna | 500 questions, estimated 625 calls | 75% one-call and 25% two-call questions match the four saved Luna traces, which took a mean 6.26 s per question. That gives about 52 minutes sequentially. Scaling reported tokens gives about **19.04 Codex credits** at standard uncached credit rates. How much usage is included or charged depends on the account. |
| Typed questions with Groq | 500 questions, estimated 625 calls | Scaling 14 recorded single-call questions gives about 454,955 input and 25,045 output tokens, or **$0.0864 gross** under uncached list rates. This assumes the same token mix for follow-up calls. Quality and latency for the full projected workload were not measured. |
| Classmate email | 100 hypothetical attempts over one month | Assume 20 opted-in recipients with five contacts each across separate campaigns, with consent and frequency checks. For eligible classroom test emails using Resend's `/emails` API, 100 is within the listed Free allowance of 3,000 per month and 100 per day. Account-wide usage, sender eligibility and limits still apply. |
| Hosted synthetic data | One scoped PostgreSQL project | Supabase lists a $0 Free plan with 500 MB of database size, 5 GB of egress and a pause after a week of inactivity. Remaining allowance and plan are account-specific. |

Luna's published standard credit rate is 2.5 credits per million uncached input tokens and 12.5 per million output tokens. The projection treats the reported input as uncached and assumes the four-question mix continues. The provider can apply different account allowances, caching and credit pricing. [Codex pricing](https://developers.openai.com/codex/pricing)

## Separate production estimate

For **50,000 eligible transactional emails in one month**, Resend lists a $20/month Pro tier including that volume. Promotional campaigns use Resend Broadcasts, whose marketing plans are priced by the number of contacts. As an example, 5,000 consented contacts receiving 10 messages each produce 50,000 sends. The marketing estimate needs a quote for 5,000 contacts and a schedule that passes the campaign's contact rules. Domain, authentication, tax, engineering and any overage are separate. The personal Gmail rehearsal establishes a small-scale delivery path. It provides no production plan or webhook-cost evidence. [Resend pricing and billing definitions](https://resend.com/pricing) · [Resend Broadcasts](https://resend.com/docs/dashboard/broadcasts/introduction)

The rehearsal used [Cloudflare Quick Tunnels](https://developers.cloudflare.com/tunnel/get-started/quick-tunnels/) for a temporary recipient link. See [cost verification inputs](cost_verification.json) for the counts and calculations. Actual cash spend still needs account statements or receipts for the services charged to the project. The browser session did not provide access to those statements during this review.
