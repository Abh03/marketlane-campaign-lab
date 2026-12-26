# Product specification

**Editable draft** · Team name and contributors pending

## Problem and product goal

MarketLane is a fictional Indian retailer with shopping and messaging history. Staff need to decide which audience to contact, which message to try and whether the resulting purchase lift justifies a rollout. The dashboard turns that decision into an auditable experiment. It keeps customers with missing consent, suppression, open service cases or other disqualifying conditions out of the eligible audience.

## Users and permissions

| User | Task |
| --- | --- |
| Viewer | Read saved campaign decisions, approved evidence and marketing answers. The server blocks edits, approval and queue actions. |
| Analyst | Review an audience, prepare two email drafts, revise copy and run a registered simulation. |
| Manager | Request review, schedule and register the test, and process a separately approved simulated queue. |
| Approver | Review or return a campaign and independently approve an eligible simulated rollout. |
| Test recipient | Confirm consent, open the classroom action link or opt out. This role uses the separate recipient service. |

## Campaign journey and acceptance checks

| Step | Expected behavior | Recorded check |
| --- | --- | --- |
| Profiles and audience | Build cutoff-safe profiles from the student pack. Fit reproducible groups and show why a contact is excluded. | Clean-start rebuild covered 5,200 profiles. Eligibility uses the saved audience rules. |
| Draft | Create a named email campaign, choose a group, fill A and B with starter copy or an optional AI draft, edit and select a shared optional catalog offer. | Both draft paths saved. Unsupported discount claims and excess shared subsidy are blocked. |
| Review and register | Managers request review and schedule. Approvers freeze the approved revision. Registration locks the rules and assigns A, B, no-email control and reserve. | A changed draft needs review. Duplicate registration preserves the assignment. |
| Evaluate | Use retained purchases per assigned customer at refund maturity. Show lift, confidence interval, margin and opt-outs. | Both original results replayed. The dashboard shows saved bounds and why each held. |
| Rollout | A qualifying result goes to a separate human approval. Recheck current eligibility and budget for each queued reserve customer. | Clean verification recorded 118 simulated attempts in a separate experiment. Retry added no receipts. |
| Ask questions | Guided questions read saved facts. Typed cross-campaign questions may use Codex or Groq to propose approved lookups and organize checked facts. | Saved records back the answers. Unsupported requests get a limit message. The viewer cannot launch or approve. |
| Hosted data | Persist synthetic drafts and role-denial audit records on Supabase. | A draft survived dashboard restart, and a viewer edit was refused and audited. |
| Live peer demonstration | Verify opt-ins, use the enrolled persona to select the matching approved copy, send to scoped classmates and record a real action. | Two classroom routes passed with a simulated provider. Two personal inboxes rehearsed part of the live path. The required actual classmate demo is deferred. |

## Screens and state transitions

**Audience** shows group statistics and contact exclusions. **Campaigns** guides staff from draft through review, approval and scheduling. **Experiment & Results** shows the frozen plan, arm counts, saved simulation and decision. **Simulated rollout** shows approval, queue, attempts, blocks and evidence. **Marketing Questions** provides guided and typed views. **Classroom test** is a separate local operator area for invitations, verification and approvals. External participants use the recipient service.

Campaign states proceed from draft to review, approved and scheduled. Returned campaigns can be edited as a new revision. Experiment decisions can remain pending, be blocked, stay on hold or qualify for separate rollout review. A qualifying email can still be blocked at dispatch if conditions change. The interface distinguishes provider acceptance, delivery state and recipient action.

The workspace rejects registration when another experiment shares customers during the same lab window. This protects its no-email control and untouched reserve through refund maturity. Processing a simulated rollout also checks protection and defers quiet-hours jobs to the next allowed Asia/Kolkata time. When a manager resumes the queue at that time, the worker checks consent, eligibility and budget again.

## Audience and outcomes

Three learned groups describe recent repeat buyers, lower-app-activity repeat buyers, and less recent buyers who still browse. A separate cohort contains customers without a known delivered order. The two saved experiments use different audiences and email pairs. Each comparison is A versus control and B versus control. Clicks describe engagement. Mature retained purchases and contribution determine whether an improvement is useful and economically acceptable under the registered rules.

The campaign builder supports synthetic email, a shared optional offer, and a matched reminder with an offer for B only. The B-only experiment requires identical base copy and registers retained contribution per assigned customer as its primary metric. The classmate flow uses explicit live permissions and separate records. The test uses fictional offers without any purchase or payment. The simulated results support decisions within the model and its assumptions. The live rehearsal demonstrates operational behavior only.

See the [experiment plan](evidence/experiment_plan.md), [scenario outcomes](evidence/scenario_results.csv) and [pending items](PENDING.md).
