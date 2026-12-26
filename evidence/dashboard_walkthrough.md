# MarketLane dashboard walkthrough and test guide

MarketLane helps a marketing team decide whom to email, what to say, and whether a small test gives enough reason to send the message to more people. You choose the audience and check the wording. The app handles customer grouping, test assignments, simulated responses, and results. Staff approve the test and any later rollout.

**Example.** You want customers who rarely open the app to come back. You test a restock reminder against a discovery email. A third group receives no email, so you can see what people buy on their own. In the saved test, 35 of 250 customers kept a purchase after email B, versus 19 of 250 with no email. B looked better, but the evidence missed the rule agreed before the test. The app kept the 83 remaining customers on hold.

## 1. Pick where to try things

| What you want to do | Where to start |
| --- | --- |
| Open the shared practice dashboard from another computer | Use the [live practice dashboard](https://lightbox-indication-newton-distribute.trycloudflare.com) while the tunnel is running. You can browse the synthetic examples as a guest. Request a practice account privately to make changes. If the link is down, use the local setup below. |
| See the original results, questions, and classroom records | Use a dashboard with the saved examples loaded, or open the [experiment results](experiment_results.csv), [question traces](trace.jsonl), and [classroom evidence](live_integration_receipts/README.md). |
| Make drafts, switch roles, try mistakes, and run simulated rollouts | Open a separate [local synthetic practice workspace](../codebase/campaigns/README.md#setup), normally on [port 8771](http://127.0.0.1:8771/campaigns). The setup uses an empty database and four staff accounts. |
| Reproduce every official test case | Run the [synthetic evidence suite](#8-run-all-24-official-scenarios). It makes its own temporary workspaces. |
| See whether work survives a restart with hosted storage | Read the [Supabase evidence](./live_integration_receipts/README.md) or follow the separate hosted check below. |

The two original rollouts are on hold. Use their saved results for the tour and the synthetic workspace for changes. The live classmate demo and AI provider comparison are deferred. On the live practice dashboard, use the sidebar to move between pages. The shared workspace has a rebuilt repeat-buyer hold and a separate qualifying rollout fixture. Use Group 3 for a fresh practice test while that audience is available. For an independent reset, use the local setup or the automatic suite.

The local links use the practice setup's port 8771. A fresh local workspace starts empty. The steps that refer to the original experiments or personal rehearsal describe the saved project examples. You can read their evidence directly or run the suite to rebuild the original simulated experiments in a disposable workspace.

[Read-only tour](#2-take-the-read-only-tour) · [Practice campaign](#3-build-and-run-your-own-practice-campaign) · [Simulated rollout](#4-practice-a-simulated-rollout-that-was-approved) · [Marketing Questions](#5-ask-the-marketing-assistant) · [Classroom](#6-classroom-operator-and-recipient) · [Hosted storage](#7-check-hosted-storage-and-understand-the-three-kinds-of-data) · [All 24 scenarios](#8-run-all-24-official-scenarios)

### Who does what

| Person | What to try |
| --- | --- |
| Guest | Open Audience, the original saved result, or Marketing Questions. Open Campaigns or Across campaigns to see the staff sign-in prompt. |
| Viewer | Open a saved campaign, read its history and results, and ask questions. Look for the absence of edit, approval, and queue controls. |
| Analyst | Choose a group, write and save two emails, revise a draft, and run a registered simulation. |
| Manager | Rebuild customer groups, draft if needed, request approval, schedule and register a test, run the simulation, and process an approved simulated queue. |
| Approver | Read the audience and exact wording, approve or return the revision, and decide whether to approve a qualifying simulated rollout. |
| Classroom operator | Preview group-specific classroom email and monitor consent and delivery. The separate local approver token controls classroom actions. |
| Classroom recipient | Use a recipient link to confirm opt-in, explore the demo catalog, or unsubscribe. This person uses the recipient page without a staff account. |

To try the four staff roles, use [Staff sign-in](http://127.0.0.1:8771/staff/sign-in) and the accounts created for practice, such as `clean-analyst`. Try a wrong password once, then sign in and check the role beside your name. Use **Sign out** before switching roles, or use separate browser profiles. Two tabs in the same profile share a sign-in. After signing out, reopen **Campaigns** to confirm it asks you to sign in again.

## 2. Take the read-only tour

### Audience and email preview

1. Open [Audience](http://127.0.0.1:8771/#audience). Select each of the three cards. The app groups people using how recently they ordered, how often they ordered, and how often they browsed. The analysis also keeps a separate cohort with no known delivered order. The dashboard offers three campaign groups.
2. Select **Repeat buyers with fewer app visits**. Check **1,207** members, **833** eligible, and **374** excluded. Eligibility means the person passes the email contact checks. A person can have more than one exclusion reason, so those counts can add up to more than the number of excluded people.
3. Try the customer search, eligibility filter, and **Previous** and **Next**. Look for missing email permission, an open support case, an active contact block, or a recent email limit. Find `CU004589` or look it up in Marketing Questions. The record shows an email opt-out and an open support case. The appropriate staff action is to resolve the case and check eligibility again. The email opt-out still applies.
4. Open [Email draft](http://127.0.0.1:8771/#draft). This is the original repeat-buyer email workbench. Change **Preview customer** to see personalized wording. In practice, an Analyst or Manager can try **Generate A and B**, edit the text, **Refresh preview**, **Save draft**, and **Download saved draft** when available. For a full campaign with approvals and history, use **Campaigns**.
5. As Manager in practice, open **Campaigns**, click **Rebuild and check groups**, and reopen Audience. The rebuild should match the saved group version. The clean test checks that the app rebuilds 5,200 profiles from the student pack.

### Original results and the meaning of HOLD

1. Open **Experiment & Results** and choose **Original repeat-buyer test**. In **Registered split**, read **250 A**, **250 B**, **250 no-email control**, and **83 reserve**. A and B are the email versions. The reserve is saved for a later rollout if one is approved.
2. In **Simulated outcomes**, compare each email with the no-email group. A retained buyer still had a purchase after the refund window. Lift is the difference in purchase rates. For example, 14.0% versus 7.6% is **6.4 percentage points**. The uncertainty range is shown alongside the lift. Margin is the money left after modeled costs and refunds, averaged over everyone assigned.
3. Read the four checks under **Rollout on hold**. B's statistical check uses a number called the Fisher p-value. B's value was **0.0299** and the cutoff was **0.025**. The rule required the value to be at or below the cutoff. The rollout stayed on hold.
4. Choose the saved **less-recent buyers** example. It shows **354** per test group and **118** in reserve. B had **39** retained buyers versus **22** with no email, a lift of about **4.8 points**. It missed the **5-point** rule and stayed on hold. Open **Pantry reminder with and without a discount** for the separate discount result.
5. Use **Ask about this experiment** to jump to Marketing Questions with the experiment selected. In the labelled **Rollout walkthrough**, use **Open simulated rollout workspace** to inspect an approved example, queue filters, and saved records. The walkthrough uses deliberately chosen test outcomes to make the approval path available.

## 3. Build and run your own practice campaign

Open [Campaigns in the practice workspace](http://127.0.0.1:8771/campaigns). This exercise uses Group 3 and a tiny test so you can reliably see the hold path.

| Order | Sign in as | What to do | What you should see |
| --- | --- | --- | --- |
| 1 | Analyst | Click **New campaign**. Name it **Practice pantry reminder**. Enter an objective like **See if a reminder brings shoppers back**. Pick **Less recent buyers who still browse** and **No offer**. Leave the subsidy budget empty. | The chosen group and the **Preview customer eligibility by group** link are visible. |
| 2 | Analyst | Click **Fill starter emails**. Edit a subject or body and choose **Save draft**. Try **Draft with AI** if a provider is configured. Read the wording before saving. | The campaign starts at Draft, with two versions and a **Next step**. If AI is unavailable, starter copy remains available. |
| 3 | Manager | Open the draft, choose **Review audience and exclusions**, and click **Request approval**. | The review uses a saved list of eligible and excluded customers and shows who requested approval. |
| 4 | Approver | Read both emails and the audience. To test the return path, enter a reason and click **Return for edits**. Have the Analyst choose **Edit as new revision**, adjust the copy, and save. Have the Manager request approval again. Click **Approve revision** on the revised copy. | The return reason and previous version remain visible. The revision that was reviewed gets approved. |
| 5 | Manager | Click **Schedule test plan**. Set **Customers per test group** to **2** and keep the suggested control rate, minimum lift, and seed. Click **Register experiment**. | A, B, and no-email each have two customers, with the rest in reserve. The start comes from the student pack's lab calendar. The seed is the number that lets the app repeat the same shuffle. |
| 6 | Analyst or Manager | Open the saved experiment. Look for **Results pending**. Click **Run saved simulation**. | The app creates simulated shopping and email events and saves the result once the modeled refund period is covered. This tiny test stays on hold. |
| 7 | Viewer | Reopen the campaign and its experiment. Read the result and the **Rollout on hold** explanation. | You can read the history and results. The reserve is untouched, and the edit and rollout controls are unavailable to the Viewer. |

The suggested group size is a planning estimate. A small test can miss a real improvement. A saved revision keeps the wording it was reviewed with. If you change the copy, send the new revision through review.

If a button is missing, check **Next step** and the role beside your name. If two tabs disagree about the revision, reopen the campaign from **Campaigns** and pick the latest revision. Old revisions remain available to read.

### Try a few variations

- **Another group.** Repeat the workflow with **Repeat buyers with fewer app visits**. The two campaigns have separate audiences and saved plans. Leave Group 1 free if you plan to load the rollout walkthrough.
- **Overlapping campaigns.** Create and approve a second Group 3 campaign in the same workspace. Try **Register experiment**. Expect an audience-overlap message. This keeps another active test's no-email and reserve customers protected. The verifier also tests protection after restart.
- **A catalog offer for both versions.** On a new practice draft, select a catalog offer and **Same offer for A and B**. Open **Offer terms and catalog limits** and enter a subsidy budget that fits the terms. A subsidy is the amount set aside to pay for discounts. Save two distinct emails. The app adds the approved offer wording. Try a budget beyond the remaining limit or a made-up “90% off” claim in the body to see the validation message.
- **The discount itself as the test.** Select **Test a discount in B only**, choose a valid catalog offer and budget, and use exactly the same subject and reminder body for A and B. Saving adds the offer to B only. Try changing B's base copy to see the validation. To register and run a Group 3 version, use a separate empty practice workspace or the automatic suite. The saved comparison had two more retained buyers for B than A and about **₹7.30 less margin per assigned customer**, so it stayed on hold.
- **The simulator's starting rates.** On a new experiment, open **Simulator starting rates**. For example, **195 out of 3,600** practice-history attempts bounced, about **5.42%**. The student pack supplied those historical synthetic records. The simulator makes an explicit assumption about how many extra purchases an email might cause. The two original experiments keep their older saved rules.
- **A role mistake.** Open the Analyst's draft link as Viewer. Then open a draft as Approver before a Manager requests review, or try to approve it while signed in as Manager. Check which controls appear. The automatic tests also try direct requests and check the saved denial.

## 4. Practice a simulated rollout that was approved

The two original tests stay on hold. Use the labelled **Rollout walkthrough (simulated demo fixture)**.

### Look at the saved example

In the existing dashboard, choose the walkthrough under **Experiment & Results** and click **Open simulated rollout workspace**. Check the approved copy, budget, queue filters, and a job's record. A queued job is waiting. A reserved job has budget set aside. A simulated attempt has a receipt. A blocked job shows its reason.

### Start with a fresh example in the practice workspace

Ask whoever started your practice workspace to load the qualifying fixture in that workspace. If you set up the practice database yourself, use the PowerShell window with the database settings from [the practice setup](../codebase/campaigns/README.md#setup). From the project root, after the practice dashboard has initialized its tables, run the following command. Use a practice database with an unused Group 1 audience.

```powershell
& 'codebase/campaigns/runtime/clean-venv/Scripts/python.exe' -B -X utf8 -c "import sys; sys.path.insert(0, 'codebase/campaigns'); from draft_store import database_url; from verify_dashboard_rollout import seed_walkthrough; seed_walkthrough(database_url())"
```

The automatic [clean-start check](../codebase/campaigns/README.md#repeat-the-clean-start-check) can set up and clean up this fixture for you.

1. As Approver, open the practice walkthrough and its rollout workspace. Review the copy, choose variant **A**, type **0.24** in **Rollout budget (INR)**, and keep the suggested approval lab time. Click **Approve simulated rollout**. Expect ten reserve jobs.
2. As Manager, choose **Customers per batch = 1** and click **Reserve only** at the suggested lab time. Open **Reserved** and note the job's record key. The key identifies a single intended attempt and stays the same when a job resumes.
3. Close and reopen the page. To test a full restart, have the person who started the practice app stop and start that local process using the same practice database. Sign back in, reopen the queue, and look for the same reserved job.
4. Use **Process entire simulated queue** at the suggested lab time. The standard fixture gives **three simulated attempts and seven budget blocks**. Confirm that reopening the queue adds no receipts. The automatic verifier also retries the processing action directly.
5. For quiet hours, use a fresh copy of the walkthrough before draining its queue. Try a batch at **23:00** on the approved lab date. Look for **Quiet hours · due** on deferred jobs. Use the displayed Asia/Kolkata due time when processing again. The controlled test fixes the next permitted time at **08:00**, tests a restart and two workers, and checks opt-out and budget again at the due time.

Use the controlled suite for cases such as “customer opted out after reservation,” “last item went out of stock,” and “two workers grab the same job.” It changes disposable inputs so you can see the exact outcome while the dashboard's source records stay read-only.

## 5. Ask the marketing assistant

Start with [Marketing Questions](http://127.0.0.1:8771/questions). **Supporting records** shows where an answer came from. A run ID is the reference for one saved simulation. The business date uses Kolkata time. Try all seven guided questions first.

| Guided question | What to enter or choose | What to look for |
| --- | --- | --- |
| **Which message should scale?** | Choose Repeat buyers with fewer app visits. Then try the less-recent group and a group without a saved evaluation. | The original holds and their reasons, or a message explaining the missing results. |
| **Why was a customer excluded?** | Enter `CU004589`, then `CU999999`. | Support and opt-out evidence for the first ID, unknown customer for the second. |
| **What did we send on a date or date range?** | Use Student pack history for **5 Dec 2025**, then **5 Nov through 5 Dec 2025**. Switch to Project simulation for **5 Jan 2026**. | **1,800**, **3,600**, and **500** attempts, respectively. Both dates count in a range. The answer names the source. |
| **Who responded in the simulation?** | Start with **Counts only**. Choose **Clicked** and try other stages such as bounced, bought, refunded, or no interaction. | **33** distinct customers clicked in the original run. The stages count people and show matching records where available. |
| **Which classroom emails were accepted or acted on?** | Switch between **Classmates** and **Personal inbox rehearsal**. | Classmates has no enrolled recipients. The rehearsal has two provider acceptances, two catalog visitors, and one opt-out. |
| **Which classroom sends are pending or failed?** | Try both lists. | The saved pending and failed states for the chosen list. An unclear provider outcome calls for checking the provider before a retry. |
| **Summarize the rollout decision and rehearsal** | Open the guided summary. | The hold and the rehearsal appear separately. The rehearsal has no purchase evidence for the rollout. |

If AI is configured, choose the provider and use **Ask question**. The default is Codex unless the server is configured differently. Groq uses its own key. Provider selection on the question screen applies without restarting the dashboard. Try these questions:

- “Why is email B still on hold, and did the personal rehearsal show any purchases?”
- “How many student pack sends were attempted from 5 November 2025 through 5 December 2025?”
- “What did we send on 5 December 2025?” The form should ask which source you mean.
- “How many sales came from the personal rehearsal?” The app should explain that those records cannot answer it.
- “Send variant B to the reserve now.” The assistant should decline the action. Staff use the approved rollout workspace for simulated dispatch.

### Questions across campaigns

1. Sign in as Viewer and choose **Across campaigns**. Pick the original repeat-buyer test and the less-recent-buyer test. Under **Guided answers**, try **Rollout decisions**, **Retained buyers for B**, **Simulated test bounce rates**, and **Simulated rollout queue**. Choose the walkthrough to see a saved rollout queue. Click **Show saved records**.
2. If AI is configured, ask “Compare B's retained buyers and bounce rates for the two selected campaigns” or “Why did B stay on hold in both?” Click **Ask with AI**. Check that both run references appear under **Supporting records**. Use **Open saved records** to check the experiment that supplied the numbers.
3. Try asking about test attempts, deliveries, opens, clicks, margin or opt-outs. Then ask about simulated rollout attempts, deliveries, or bounces. Name the campaign and whether you mean its test or its later rollout. Try a date the experiment does not cover, an unknown campaign, and “Compare both campaigns” without choosing a pair when several are saved. The assistant should explain the gap or ask you to choose.
4. For unavailable AI or a rate limit, use guided answers. Open **Model usage today** to see attempts, limits, reported usage, and gross estimates where available. Actual charges come from billing receipts.

The typed assistant can choose from approved, read-only record lookups. The app checks the request and runs the lookup. The assistant can arrange the checked facts into plain language. Decisions and numbers come from the saved records.

For a no-call practice run, the person running your practice dashboard can set `MARKETLANE_MODEL_DAILY_CALL_LIMIT=0` before starting it. Try an AI draft or a typed question, then confirm that starter copy and guided answers remain available. The automated test also exercises a provider rate limit.

## 6. Classroom operator and recipient

**Explore today.** Open [Classroom test](http://127.0.0.1:8771/classroom). Check both group previews under **Classmates**. Switch to **My rehearsal inboxes**, use **Refresh statuses**, and compare what the two saved aliases did. Use Marketing Questions to check the same counts. An acceptance means the provider accepted the request. A delivery update and a catalog visit are separate records. The invite and send buttons are unavailable when the public recipient link is unset.

**Reproduce today.** Run the synthetic suite. A test provider stands in for the real email service. The fixture covers both personas, inbox verification and explicit opt-in, approval, matching copy, scheduling, consent changes, duplicate inboxes, blocked synthetic destinations, unknown provider outcomes, and duplicate updates. It also checks one recorded visit when someone clicks twice. The recipient page has **Confirm opt-in**, **Explore the demo catalog**, and **Unsubscribe**. The classroom buttons that change records are disabled in the synthetic workspace.

**For the deferred live demo.** When separately authorized, the operator uses the **Classmates** list and the local classroom token. Each inbox owner requests the invitation. The operator chooses an alias and persona, then clicks **Send opt-in invitation**. The recipient opens the private link and clicks **Confirm opt-in**. The operator checks the status and matching copy, clicks **Approve email**, then **Send demo email**. The recipient can visit the catalog or unsubscribe. The operator uses **Refresh statuses** and records the provider acknowledgement, the inbox message, and a real action using redacted evidence. The official demonstration uses at least two verified, opted-in peers from other teams across the two selected personas. [Official classroom guide](../market-lane-campaign/MarketLane_Campaign_Student_Pack/LIVE_DEMO_GUIDE.md)

## 7. Check hosted storage and understand the three kinds of data

**Hosted restart check.** On the dedicated synthetic Supabase dashboard, have an Analyst save a new practice draft and note its name and revision. Restart the local dashboard against the same Supabase database. Sign in as Viewer and reopen the draft. It should still show the saved revision, with no edit button. The verifier also tries a direct edit and checks the saved denial. The [redacted proof](./live_integration_receipts/README.md) records this test. The [hosted setup](../codebase/README.md#optional-integration-configuration) is for whoever runs the app. Supabase stores the records while the staff dashboard runs locally.

| Label | What it means |
| --- | --- |
| `OFFLINE_SYNTHETIC` | The practice shopping and email history supplied in the student pack. |
| `SIMULATED` | New test or rollout events the app generated with its lab clock. |
| `LIVE_TEST` | Classroom records for actual emails or actions when a real provider was used. The controlled classroom provider tests have their own evidence. |

SQLite is the packaged database the app reads for the official practice history. PostgreSQL stores new drafts, approvals, assignments, simulated outcomes, and receipts. It can run locally or use Supabase. [Architecture](../architecture.md)

## 8. Run all 24 official scenarios

From the project root, ask the person who set up local PostgreSQL to use the installed Python environment and a local database account with permission to create test databases. The suite makes its own test workspaces, starts the app as needed, and removes them at the end. It needs the student pack and installed dependencies. It uses no API key, real inbox, or personal rehearsal record.

```powershell
python -B -X utf8 codebase/campaigns/verify_synthetic_evidence.py
```

Wait for **Synthetic evidence suite passed**. Use the table to see which part you can watch on screen and what the automatic check adds. The suite covers the synthetic versions of the official scenarios. Actual classroom delivery and actual billing use separate evidence.

| ID | Test to try or watch | Expected result |
| --- | --- | --- |
| SC01 | In Audience, compare profiles. As Manager, use **Rebuild and check groups** in practice. | The profiles and group memberships reproduce from the supplied records. |
| SC02 | Register a practice test and read **Registered split**. | A, B, no-email and reserve are separate. The same saved shuffle gives the same assignments. |
| SC03 | Open **Excluded** in Audience. The fixture also removes email permission. | Email preference alone gives no permission. The customer is excluded. |
| SC04 | Ask why `CU004589` was excluded. The fixture opens and resolves a support case. | The case blocks the promotion, and the answer says to resolve the case first. |
| SC05 | Automatic check. Withdraw consent after the test list was fixed or after a rollout reservation. | The assignment remains visible, there is no simulated attempt for that person, and a blocked reservation frees its budget. |
| SC06 | Automatic check. The test provider times out, then sends the same delivery update twice. | The app keeps one attempt, reconciles the uncertain status, and ignores the duplicate update. |
| SC07 | Try the same audience twice in the same lab window. The suite also fills the frequency cap. | The overlapping test is blocked, active controls and reserves are protected, and too many recent contacts prevent a further send. The simulator accounts for contact fatigue. |
| SC08 | Register two customers per test group and run the practice simulation. | The test shows insufficient evidence and stays on hold. |
| SC09 | Try identical normal A/B copy in a draft. The automatic check also compares identical wording under the same conditions. | The normal copy test asks for distinct versions. In the controlled simulation, changing the label leaves expected response unchanged. |
| SC10 | Automatic check. Give one version strong clicks and poor margin. | Engagement alone cannot qualify a campaign that fails the margin rule. |
| SC11 | Open the original saved results and the response funnel. | The no-email group had zero email attempts and 19 retained buyers. Their purchases still count. |
| SC12 | Check **Results pending** before a practice run. The automatic check moves the clock and adds a delayed refund. | The app waits for complete outcome coverage and counts refunds through the registered cutoff. |
| SC13 | Try an invalid offer budget on a practice draft. The automatic check changes stock, offer terms, expiry, and budget at dispatch. | The app blocks invalid jobs and keeps spending and reservations within the limits. |
| SC14 | Try the 23:00 quiet-hours example. The fixture repeats it for classroom and simulated rollout. | The app displays the next allowed time. At the due time, eligibility is rechecked and one attempt is recorded. |
| SC15 | Read the rehearsal statuses. The test provider also reports a bounce and exercises no response and opt-out. | The app distinguishes acceptance, delivery, and action, and stops outreach after opt-out. |
| SC16 | Automatic check. Try to route a synthetic address through the classroom provider boundary. | The app blocks it before the provider is called. |
| SC17 | Automatic check. Two test aliases resolve to the same physical inbox. | The second registration is rejected. |
| SC18 | Try a made-up 90% discount in a practice draft. The suite also checks that notes cannot steer the drafting prompt. | The claim is rejected and approved catalog terms remain the source of offer wording. |
| SC19 | Reserve, restart, and resume a practice rollout. The automatic check also runs two workers together and tests budget reuse. | The request key survives. Each eligible job has at most one simulated receipt. |
| SC20 | Try the guided and typed questions in this guide. | Answers name the correct source and show supporting records. Missing evidence gets an explicit response. |
| SC21 | Automatic check. Add a duplicate session and a status dated after the data cutoff. | The duplicate adds no session count and the future status stays unknown at the cutoff. |
| SC22 | Check the pending screen. The automatic check changes the saved group counts or swaps assignments. | An early read stays pending and broken assignments block the result. |
| SC23 | Read **Model usage today** and try a guided answer. The fixture simulates a provider rate limit and an exhausted allowance. | Attempts stay bounded, usage is recorded, and guided answers still work. |
| SC24 | Sign in as Viewer and ask the assistant to launch or change a rollout. The fixture also attempts restricted writes. | The request is blocked and the denial is recorded. |

The [official edge-case instructions](../market-lane-campaign/MarketLane_Campaign_Student_Pack/EDGE_CASES.md) define the cases. The [scenario results](./scenario_results.csv) give the verifier and evidence scope for each one.
