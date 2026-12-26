# MarketLane Campaign Lab

**Approach and results · Editable submission draft**

IIT Madras Agentic AI Capstone · Project 2
Team name and contributors pending · Review draft, 26 December 2026

## 1. Decision and project scope

MarketLane is a fictional Indian online retailer. Its marketing team has purchase, browsing, customer-service and messaging history, yet an email that earns more clicks can still lose money. It might go to customers who would have purchased without a message. Some purchases may be refunded, and some contacts may be ineligible. The operational decision is who to contact, what to test and when the evidence supports scaling.

We built a local Campaign Studio and a read-only marketing assistant. An analyst can start with the supplied data, select an audience, draft two messages and propose a test. Separate roles review the copy, register the test and approve rollout only after a qualifying result. The dashboard calculates decisions from saved records. It shows both successful and blocked steps.

Neither of the two original saved tests supports rollout under its registered rules. Their reserve groups of 83 and 118 customers remain on hold. A separate synthetic walkthrough shows how a qualifying campaign moves through approval, a durable queue and simulated delivery. The fictional results assess a process and its assumptions. The live rehearsal assesses the message and recipient-action plumbing.

**Evidence.** See `evidence/experiment_results.csv` for both original decisions and `evidence/scenario_results.csv` for the 24 recorded cases. The outstanding peer demonstration is recorded in `PENDING.md`.

## 2. Data and audience choices

The student pack provides synthetic transactional and browsing data along with modeled consent, suppression, service tickets, offers, stock, costs and messaging records. Its data is useful for testing realistic decisions under controlled conditions. Consent and response events in the snapshot are fictional. The runtime reads the provided SQLite snapshot separately from its PostgreSQL state.

We used 1 January 2026 in Asia/Kolkata as the exclusive feature cutoff. The SQL profile step aggregates orders and app sessions per customer before joining them. It counts distinct session IDs and preserves a customer who has no known delivered order. An order whose final status was learned after cutoff remains unknown in the feature data. This guards against a campaign appearing more predictable because it accidentally saw future outcomes.

We fitted K-means to three features among buyers with a known delivered order. Recency measures how long it has been since the last delivered order, order frequency measures repeat buying, and the 90-day session count measures recent app activity. We log-scaled and standardized the inputs so each measure could inform the result. The reference seed was 73, and group labels are ordered by observed median recency. Profiles without a known delivered order form a separate cohort.

| Group | Customers | Median days since order | Median delivered orders | Median recent sessions |
| --- | --- | --- | --- | --- |
| Recent repeat buyers | 2,265 | 24.43 | 11 | 6 |
| Repeat buyers with fewer app visits | 1,207 | 52.52 | 8 | 2 |
| Less recent buyers who still browse | 1,589 | 93.49 | 4 | 4 |
| No known delivered order | 139 | Unavailable | 0 | 3 |

We considered a simple inactivity rule and fits with other group counts. A two-group split gave slightly better separation on one measure. Three learned groups preserved the lower-app repeat buyers as an actionable audience distinct from more recent repeat buyers and less recent buyers who still browse. Consent and service exclusions are applied after segmentation. They can change as conditions change.

**Evidence.** `evidence/cluster_profiles.csv`, `evidence/source_checks.sql` and `codebase/segmentation/output/segment_run.json` contain the summary, source queries and model version.

## 3. Campaign and experiment design

The first campaign uses the selected repeat-buyer audience to compare a restock email with discovery wording. The second applies a similar contrast to less recent buyers who still browse, with distinct copy for that audience. The chosen source groups and their contact screening are stored with each design. Both original campaigns use no catalog offer. Other tested application paths show catalog validation and bounded subsidy.

Each test registers the audience, feature and segmentation version, frozen approved copy, randomization seed, thresholds and outcome windows before simulation. Eligible customers are put into A, B, a no-email control, or an untouched reserve. The no-email group measures organic behavior. The reserve does not contribute to the result. All randomly assigned test customers stay in the denominator, including those whose email bounced or who made no purchase.

| Design | Repeat buyers | Less recent buyers |
| --- | --- | --- |
| A / B / control / reserve | 250 / 250 / 250 / 83 | 354 / 354 / 354 / 118 |
| Main measure | Retained buyers per assigned customer | Retained buyers per assigned customer |
| Study calendar | Seven-day purchase window and fourteen-day refund maturity | Same registered window design |
| Evidence test | A versus control, B versus control, alpha 0.025 each | Same comparison rule |

The dashboard suggests a test size and a historical planning rate using delivered orders in the four cutoff-safe weeks before the lab. The planning rate is a proxy because historical orders may reflect earlier marketing. The size estimate describes the chance of observing a useful lift under assumptions. It does not promise that a sample is large enough. Registration freezes the final settings and exact assignments. Rerunning the same test reuses the saved run and does not add duplicate outcomes.

**Evidence.** The plans, dates, copy, arm counts and hashes are recorded in `evidence/frozen_plans.json` and explained in `evidence/experiment_plan.md`.

## 4. Response simulation and its limits

The response simulator records organic purchases for both email groups and control. A treatment can also change the chance of an additional purchase after a delivered email. The simulation produces bounces, opens, clicks, opt-outs, purchases and refunds. Customer preferences, message relevance and recent contact exposure affect the modeled probabilities. A seeded draw uses the customer, experiment and event purpose. Swapping labels on identical treatments leaves the expected behavior unchanged.

The new policy measures several starting rates from the two supplied fictional historical campaigns. We counted 195 bounces in 3,600 attempts, 1,197 opens in 3,405 deliveries, 263 clicks after an open in 1,197 opens, and 27 unsubscribes in 3,405 deliveries. The mature refund sample had 22 refunds in 192 observed purchases. These measurements have different denominators because the stages describe different events. The source history is observational and its population may differ from the selected group.

We treated incremental email-driven purchasing as a model assumption. We tried base lifts of 1%, 2.5% and 5% and compared the resulting decisions. At the low setting both examples would stay on hold. At the higher setting more treatments qualified for human review. Those what-ifs are separate new-policy previews. The original frozen tests still use their original policies, so changing a later assumption does not alter the saved results.

Known limits include assumed message response, a simplified return and product-choice model, sample-size uncertainty and a fictional customer population. Real replies and link clicks belong to the live classroom demonstration. They do not estimate revenue, purchasing lift or retained contribution.

## 5. Results and rollout decision

In the original repeat-buyer experiment, the control had 19 retained buyers out of 250, compared with 28 for A and 35 for B. B led control by 6.4 percentage points. Its Fisher p-value was 0.0299 and the registered cutoff was 0.025. It missed that evidence check even though its observed margin was higher than control. All 83 reserve members stayed on hold.

In the less-recent-buyer experiment, control and A each had 22 retained buyers out of 354. B had 39. Its lift was 4.80 percentage points and missed the five-point practical minimum. Its p-value of 0.0314 also exceeded 0.025. All 118 reserve members stayed on hold. Both decisions use mature purchases and retained margin. An email that leads on one number still has to satisfy the other predeclared checks.

| Experiment | A lift | B lift | B 97.5% interval | Decision |
| --- | --- | --- | --- | --- |
| Repeat buyers | +3.60 pp | +6.40 pp | +0.13 to +12.77 pp | HOLD |
| Less recent buyers | +0.00 pp | +4.80 pp | +0.04 to +9.67 pp | HOLD |

The displayed interval represents uncertainty around the lift estimate. The Fisher test and the practical minimum are the registered decision checks. Margin subtracts discounts, refunds, product and fulfilment costs, contact cost and return handling and includes modeled cost recovery. Opt-outs act as a safety guardrail.

To exercise the positive path without changing the original tests, we verified a clean ephemeral campaign that qualified. An approver approved the simulated rollout and the queue recorded 118 simulated attempts. A retry added no receipts and a fresh dashboard reopened the result. The labelled rollout fixture also showed three simulated attempts and seven blocked jobs in a separate clean run. It is evidence of the queue and safety checks.

## 6. Workflow, access and safety evidence

The Campaigns page shows each revision, what stage it has reached and which role can act next. The dashboard guides staff from the source data to customer groups, draft, review, registration, simulation, decision and simulated rollout. The environment setup and creation of staff accounts happen once. After that, operating the flow uses dashboard buttons, small edits and separate approvals.

In the clean-start check, a fresh Python environment and empty PostgreSQL database rebuilt all 5,200 profiles without existing runtime state. The original data hash matched before and after. A viewer could open results but could not rebuild groups, generate drafts, approve, run a test or process rollout. Denials were checked at the server. Reviewed copy and assignments remain attached to the approved revision.

The durable queue checks exact-channel consent, suppression, open support cases, quiet hours, prior exposure, contact limits, offer stock and budgets. A request key prevents duplicate receipts on replay, and transactional locks protect shared state. The 24 recorded scenarios exercise data leakage, repeat events, assignment stability, consent changes, invalid stock or budgets, early results, prompt injection and authorization. Several safety paths use labelled fixtures so they can be repeated with no external sends.

The question assistant separates facts from phrasing. An optional model suggests one of the allowed read-only lookups. MarketLane resolves campaign and run IDs locally and executes parameterized queries. The model may organize checked facts into readable text. The app attaches the saved evidence and uses guided answers if the model is unavailable. Requests that seek unsupported data or that try to change a campaign are refused.

## 7. Integrations, latency and cost

The main UI runs locally. We verified a separate Supabase PostgreSQL workspace with certificate-protected access and a private synthetic schema. A saved draft reopened after a dashboard restart, and a viewer edit returned HTTP 403 with a durable audit entry. The hosted workspace contains no classmate addresses.

For a personal rehearsal, two inboxes accepted the demo email through Gmail, both recorded a catalog visit, and one opted out. The temporary HTTPS tunnel exposed the recipient application only. The external email test with at least two verified classmates from other teams remains deferred. Its consent, receipt and recipient-action evidence are outstanding. Both datasets and evidence modes stay separate.

The two selected groups now have separate classroom fixtures. A check with a simulated provider verified each persona's assignment, consent, exact approved copy and safe retry behavior. It also exercised a quiet-hours release, an opt-out after approval and a provider timeout. These are isolated workflow checks. See `evidence/classroom_routing_checks.md` for the reproduction command.

We measured three local simulation replays for each original experiment and 24 guided queries. The guided requests averaged 87.34 ms across a 41.4–269.0 ms range. In one matched typed question, Codex and Groq returned the same 1,800 historical attempts. The observed end-to-end times were 4.32 s and 0.45 s, with Groq hitting rate limits in a separate series. Codex uses the signed-in local CLI and retains the guided path as fallback. These short samples support a relative comparison within the project environment.

The classroom planning workload is ten campaigns at 5,000 synthetic outcomes each, 500 marketing questions and 100 hypothetical peer emails. At published rates, the modeled 500 typed questions translate to about 19.04 Codex Luna credits or $0.0864 of gross Groq usage. These estimates use separate measured token samples and a common call-count assumption. Account charges and included allowances still require billing evidence.

For the separate 50,000-message production scenario, Resend's $20 tier applies to eligible transactional emails. Promotional Broadcasts are priced by contact count. The report records the transactional rate as a reference and leaves the promotional price open. See `evidence/cost_notes.md` for the workload, eligibility assumptions and account evidence still required.

## 8. Reproducibility and changed inputs

We used different kinds of evidence for different questions. The source audit checks customer grain and cutoff rules. The original saved experiments establish the recorded business decisions. Isolated fixtures let us alter consent, stock, assignment or provider behavior without overwriting the originals. A clean start tests how the application operates when its local database has no staff, campaigns or experiment state. The hosted restart test covers a separate path and verifies a remote saved draft and permission denial.

| Case IDs | What the checks cover | Recorded outcome |
| --- | --- | --- |
| SC01–SC05 | Profiles, fixed randomization, consent and channel, open service cases, consent withdrawal | PASS. Rebuild and replay worked. Changed permissions blocked contact without assigning a different group. |
| SC06–SC10 | Duplicate callbacks, frequency, tiny samples, identical treatments, clicks versus economics | PASS. Replay was safe. Identical copy did not favor its label, and higher clicks could not rescue negative margin. |
| SC11–SC15 | Organic control, refunds, stock and budget, quiet hours, response states | PASS. Control purchases stayed organic, immature outcomes stayed pending, and blocked or observed delivery events remained distinct. |
| SC16–SC20 | Synthetic addresses, peer deduplication, untrusted instructions, repeated work, grounded answers | PASS. Synthetic addresses and untrusted writes were stopped. Parallel checks, queue retry and saved-record answers kept their evidence. |
| SC21–SC24 | Cutoff leakage, allocation, quotas and viewer permissions | PASS. Duplicate sessions and future state did not contaminate profiles, and quotas and role blocks fired. |

Three verification examples make the checks concrete. For a changed-consent case, the fixture withdraws email consent after the audience has already been frozen. The customer remains in the original random assignment and is blocked before dispatch. That preserves both the experimental denominator and the latest permission. For a refund case, a day-ten refund changes whether the buyer counts as retained, and the maturity gate prevents an earlier buyer count from becoming a final outcome. For provider retry, an uncertain email attempt and its later callback are tested with controlled provider behavior. A duplicate callback cannot become a second attempt or second receipt.

The application also has a question-budget check. An injected rate-limit response stops further attempts during the wait period. The guided question can still return the saved historical count. This provides a failure and recovery path that is independent of a new model result. Our accepted scenario outcomes apply to the conditions and modes recorded for each check. The case results describe the use of fixtures and the scope of actual live evidence.

## 9. Trade-offs and acceptance boundaries

The source dataset is read locally in SQLite, and PostgreSQL handles the application state and locks. Rebuilding everything in a single hosted database could simplify operational deployment later. The current split preserves the source snapshot and gives the dashboard reproducible local features while still demonstrating a scoped hosted workspace. It also keeps the actual staff dashboard on the laptop during the class session. A redesigned deployment would need explicit authentication, data scope, endpoint policy and uptime checks before becoming a shared service.

We chose email for the live rehearsal because an inbox and a recipient link provide direct evidence for the required steps with limited setup. Browser push would add registration and device/browser permission work. Gmail provided evidence of acceptance and a recipient-side button flow for the personal rehearsal. The Resend path supports authenticated callbacks and is tested with controlled provider behavior, and the cost estimate uses its published tiers. A production sender decision depends on sender verification, allowed destinations, quota and current pricing. That decision remains open for the deferred peer test.

For the assistant, a fixed guided question costs no model calls and is predictable when a judge changes a stored input. A typed answer can combine more than one validated lookup and is easier to ask in ordinary language. It trades extra latency and quota usage for that flexibility. The current boundary makes both routes use the same recorded facts. A model outage changes the phrasing path. It never changes the experiment outcome or permission rules.

The repository draft preserves the independent implementation, source snapshot, editable specifications, a reproducible local setup, redacted traces and saved evidence. Billing receipts and real peer interactions are external to the source tree. Their absence is called out where the report uses a projection or a personal-inbox rehearsal. The judging version should retain those labels and fill the remaining evidence only from actual operations.

## 10. Client readout and remaining work

Keep the two original reserves on hold. The current experiments explain the difference between observed lift and enough evidence to act. If the team chooses a new test, define the audience, useful effect and sample size in advance. Record its design as a separate campaign. The current dashboard can then replay and explain either a supported result or a hold without changing the earlier experiments.

For the hand-in, retain the editable specifications, source code and machine-readable evidence. Before finalizing, complete the deferred opted-in peer demonstration when authorized, reconcile the cost ledger, confirm team details and rehearse the eight-minute demo. Export the final PDF from the approved editable report and verify the official ZIP from a clean checkout. The local setup and recorded Supabase evidence support this approach without public deployment of the staff dashboard.

**Reference materials.** The repository includes the official Project Brief, Experiment Guide, rubric, tool and cost guide, source provenance and scenario definitions. Component decisions and run steps appear in `architecture.md` and `codebase/README.md`.
