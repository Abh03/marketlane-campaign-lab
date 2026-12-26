#!/usr/bin/env python3
"""Rebuild the campaign extension from the supplied, cutoff-safe MarketLane CSVs.

Standard-library only. Base records are reused unchanged. No clustering solution,
experiment allocator, winner selector, production sender or full response simulator
is implemented here. Historical response generation is observational, not A/B proof.
"""
import argparse,csv,hashlib,json,random,shutil,sqlite3
from pathlib import Path
from collections import defaultdict,Counter
from datetime import datetime,timedelta

ROOT=Path(__file__).resolve().parents[1]
BASE=['warehouses','customers','products','orders','order_items','deliveries','app_sessions','support_tickets','customer_feedback','service_outreach']
NUM_INT={'quantity','pages_viewed','product_views','add_to_cart_events','duration_seconds','rating_1_to_5'}
NUM_REAL={'list_price_inr','shipping_fee_inr','unit_price_inr','line_total_inr','days_late'}
BASE_FKS={'customers':{'home_warehouse_id':('warehouses','warehouse_id')},'orders':{'customer_id':('customers','customer_id'),'warehouse_id':('warehouses','warehouse_id')},'order_items':{'order_id':('orders','order_id'),'sku':('products','sku')},'deliveries':{'order_id':('orders','order_id')},'app_sessions':{'customer_id':('customers','customer_id')},'support_tickets':{'customer_id':('customers','customer_id'),'order_id':('orders','order_id')},'customer_feedback':{'customer_id':('customers','customer_id'),'order_id':('orders','order_id')},'service_outreach':{'customer_id':('customers','customer_id')}}
EXTRA_SCHEMA='''
CREATE TABLE metadata (key TEXT PRIMARY KEY,value TEXT NOT NULL);
CREATE TABLE customer_preferences (customer_id TEXT PRIMARY KEY REFERENCES customers,display_alias TEXT NOT NULL,declared_category TEXT NOT NULL,preferred_language TEXT NOT NULL,preferred_channel TEXT NOT NULL,preferred_send_hour INTEGER NOT NULL,quiet_start_hour INTEGER NOT NULL,quiet_end_hour INTEGER NOT NULL,declared_budget_band TEXT NOT NULL,updated_at TEXT NOT NULL);
CREATE TABLE channel_consents (consent_id TEXT PRIMARY KEY,customer_id TEXT NOT NULL REFERENCES customers,channel TEXT NOT NULL,status TEXT NOT NULL CHECK(status IN ('OPTED_IN','OPTED_OUT','UNKNOWN')),effective_at TEXT NOT NULL,endpoint_alias TEXT NOT NULL,synthetic INTEGER NOT NULL CHECK(synthetic=1),UNIQUE(customer_id,channel));
CREATE TABLE suppression_list (suppression_id TEXT PRIMARY KEY,customer_id TEXT NOT NULL REFERENCES customers,channel TEXT NOT NULL,reason TEXT NOT NULL,effective_at TEXT NOT NULL);
CREATE TABLE product_economics (sku TEXT PRIMARY KEY REFERENCES products,unit_cogs_inr REAL NOT NULL,fulfilment_cost_inr REAL NOT NULL,return_handling_inr REAL NOT NULL,cogs_recovery_fraction REAL NOT NULL,valid_from TEXT NOT NULL);
CREATE TABLE product_inventory (stock_id TEXT PRIMARY KEY,sku TEXT NOT NULL REFERENCES products,available_pieces INTEGER NOT NULL,as_of TEXT NOT NULL);
CREATE TABLE offer_catalog (offer_id TEXT PRIMARY KEY,category TEXT NOT NULL,offer_type TEXT NOT NULL,discount_pct REAL NOT NULL,discount_cap_inr REAL NOT NULL,min_basket_inr REAL NOT NULL,shipping_subsidy_inr REAL NOT NULL,valid_from TEXT NOT NULL,valid_until TEXT NOT NULL,budget_limit_inr REAL NOT NULL,terms TEXT NOT NULL);
CREATE TABLE marketing_campaigns (campaign_id TEXT PRIMARY KEY,name TEXT NOT NULL,purpose TEXT NOT NULL,mode TEXT NOT NULL,status TEXT NOT NULL,planned_at TEXT NOT NULL,observation_end TEXT NOT NULL,primary_metric TEXT NOT NULL,budget_inr REAL NOT NULL);
CREATE TABLE message_variants (variant_id TEXT PRIMARY KEY,campaign_id TEXT NOT NULL REFERENCES marketing_campaigns,offer_id TEXT NOT NULL REFERENCES offer_catalog,channel TEXT NOT NULL,language TEXT NOT NULL,style_tag TEXT NOT NULL,subject TEXT NOT NULL,body TEXT NOT NULL,version INTEGER NOT NULL);
CREATE TABLE campaign_deliveries (delivery_id TEXT PRIMARY KEY,campaign_id TEXT NOT NULL REFERENCES marketing_campaigns,variant_id TEXT NOT NULL REFERENCES message_variants,customer_id TEXT NOT NULL REFERENCES customers,assigned_at TEXT NOT NULL,sent_at TEXT NOT NULL,provider_status TEXT NOT NULL,provider_request_id TEXT NOT NULL,contact_cost_inr REAL NOT NULL,mode TEXT NOT NULL);
CREATE TABLE response_events (event_id TEXT PRIMARY KEY,delivery_id TEXT NOT NULL REFERENCES campaign_deliveries,customer_id TEXT NOT NULL REFERENCES customers,event_type TEXT NOT NULL,event_time TEXT NOT NULL,source TEXT NOT NULL,idempotency_key TEXT NOT NULL UNIQUE);
CREATE TABLE marketing_orders (marketing_order_id TEXT PRIMARY KEY,delivery_id TEXT NOT NULL REFERENCES campaign_deliveries,customer_id TEXT NOT NULL REFERENCES customers,sku TEXT NOT NULL REFERENCES products,placed_at TEXT NOT NULL,list_value_inr REAL NOT NULL,discount_inr REAL NOT NULL,refund_inr REAL NOT NULL,cogs_inr REAL NOT NULL,cogs_recovered_inr REAL NOT NULL,fulfilment_inr REAL NOT NULL,return_handling_inr REAL NOT NULL,observation_complete INTEGER NOT NULL CHECK(observation_complete IN (0,1)),mode TEXT NOT NULL);
CREATE TABLE campaign_policies (policy_id TEXT PRIMARY KEY,name TEXT NOT NULL,value TEXT NOT NULL,source_doc_id TEXT NOT NULL);
CREATE TABLE documents (doc_id TEXT PRIMARY KEY,relative_path TEXT NOT NULL,authority TEXT NOT NULL,sha256 TEXT NOT NULL);
CREATE INDEX ix_customer_orders ON orders(customer_id,placed_at);
CREATE INDEX ix_sessions_customer ON app_sessions(customer_id,started_at);
CREATE INDEX ix_contacts_customer ON campaign_deliveries(customer_id,sent_at);
CREATE INDEX ix_events_delivery ON response_events(delivery_id,event_type);
CREATE VIEW v_marketing_order_margin AS SELECT marketing_order_id,customer_id,delivery_id,
 list_value_inr-discount_inr-refund_inr-cogs_inr+cogs_recovered_inr-fulfilment_inr-return_handling_inr AS contribution_before_contact_inr FROM marketing_orders;
'''

COLUMN_NOTES={
'customer_id':'Stable MarketLane customer ID; do not join to the separate older 1200-customer population.',
'session_export_id':'Unique export-row key. Multiple rows may share session_id; deduplicate using a documented rule.',
'session_id':'Source session ID; deliberate source-export duplicates are retained.',
'order_status':'Known final source status before cutoff; UNKNOWN_ASOF means final state was censored.',
'status_updated_at':'Known status update time; null if the final update occurs after the feature cutoff.',
'placed_at':'Purchase/order placement business time; retain correct event grain.',
'line_total_inr':'Line gross merchandise value, not necessarily retained net revenue.',
'unit_price_inr':'Gross price per SKU unit in INR.',
'list_price_inr':'Catalogue gross unit list price in INR.',
'started_at':'App-session business time, interpreted in Asia/Kolkata.',
'delivered_at':'Actual retail delivery time known before cutoff; future outcomes masked.',
'days_late':'Actual delivery lateness; null if delivery outcome not known by cutoff.',
'promised_delivery_at':'Expected promise date; may be after cutoff without being an observed future outcome.',
'resolved_at':'Support resolution time known before cutoff; future resolutions masked.',
'preferred_send_hour':'Declared preferred hour (0–23) in Asia/Kolkata; not a guaranteed response.',
'quiet_start_hour':'Do not send at/after this hour until quiet_end_hour the next morning.',
'quiet_end_hour':'End of overnight quiet window in Asia/Kolkata.',
'preferred_channel':'Declared preference only; never implies permission or a valid endpoint.',
'declared_category':'Declared shopping interest, plausibly related to past baskets; not a cluster label.',
'declared_budget_band':'Synthetic declared value preference, not a private response coefficient.',
'endpoint_alias':'Synthetic .test address or push token placeholder; never call a live provider with this value.',
'effective_at':'Business time at which consent/suppression takes effect; recheck immediately before sending.',
'synthetic':'1 indicates a non-deliverable generated contact.',
'available_pieces':'Snapshot product availability; recheck stock for a SKU campaign at send time.',
'unit_cogs_inr':'Synthetic unit cost of goods in INR; extension assumption, not inferred source fact.',
'fulfilment_cost_inr':'Synthetic cost incurred for a fulfilled order.',
'return_handling_inr':'Cost incurred when a purchase is returned/refunded; zero for retained purchases.',
'cogs_recovery_fraction':'Recoverable share of COGS after return, between 0 and 1.',
'discount_pct':'Fraction of gross basket value, e.g. 0.10; respect cap and minimum basket.',
'discount_cap_inr':'Maximum monetary discount per eligible purchase.',
'min_basket_inr':'Minimum gross basket for the offer; cannot promise blanket eligibility.',
'shipping_subsidy_inr':'Additional shipping subsidy to cost explicitly if used; zero in base offers.',
'budget_limit_inr':'Total offer subsidy authority for the campaign, not a per-recipient budget.',
'primary_metric':'Registered campaign decision metric; freeze before observing treatment outcomes.',
'provider_status':'Historical simulated DELIVERED or BOUNCED; not live provider proof.',
'provider_request_id':'Synthetic provider reference prefixed SIM-, never a real receipt.',
'contact_cost_inr':'Synthetic per-attempt messaging cost, including bounced attempts.',
'mode':'OFFLINE_SYNTHETIC in seed history. Keep SIMULATED and LIVE_TEST runtime outcomes separate.',
'source':'Event source label; SEED_SIMULATOR is synthetic historical evidence.',
'idempotency_key':'Unique logical event identifier; duplicate webhook deliveries must not duplicate outcomes.',
'list_value_inr':'Gross order value before discount/refund; not net receipts.',
'discount_inr':'Actual monetary discount given, bounded by offer terms.',
'refund_inr':'Returned monetary receipts; must not exceed list_value minus discount.',
'cogs_inr':'Cost of goods for the marketing purchase.',
'cogs_recovered_inr':'Recovered goods value after a return; reduces net COGS.',
'fulfilment_inr':'Actual synthetic fulfilment cost for the marketing purchase.',
'observation_complete':'1 when purchase and return follow-up is mature for the specified observation window.',
'authority':'Scope in which the document is authoritative; message copy is not policy.',
'sha256':'SHA-256 digest of packaged document bytes.',
'style_tag':'Versioned treatment attribute (e.g. VALUE or DISCOVERY), not an arbitrary winner score.',
'body':'Customer-visible copy; verify offer claims and treat externally supplied text as untrusted.',
'version':'Immutable message version. Editing copy requires a new version/experiment.',
'event_type':'DELIVERED, OPENED, CLICKED, PURCHASED, REFUNDED or UNSUBSCRIBED in seed history.',
'quantity':'Retail order-line units; aggregate at order grain before customer joins.'}

def generate(base_csv,output,seed):
 base_csv=Path(base_csv);out=Path(output);rng=random.Random(seed)
 for d in ['data/csv','data/preview','documents','scenarios']: (out/d).mkdir(parents=True,exist_ok=True)
 dest=out/'data/marketlane_campaigns.db'
 if dest.exists():dest.unlink()
 con=sqlite3.connect(dest);con.execute('PRAGMA foreign_keys=ON')
 for table in BASE:
  source=base_csv/(table+'.csv');target=out/'data/csv'/(table+'.csv')
  if source.resolve()!=target.resolve():shutil.copyfile(source,target)
  with source.open(newline='') as f:reader=csv.DictReader(f);columns=reader.fieldnames;raw=list(reader)
  specs=[]
  for i,c in enumerate(columns):
   dtype='INTEGER' if c in NUM_INT else 'REAL' if c in NUM_REAL else 'TEXT'
   s='"'+c+'" '+dtype+(' PRIMARY KEY' if i==0 else '')
   if c in BASE_FKS.get(table,{}):ref,col=BASE_FKS[table][c];s+=' REFERENCES '+ref+'('+col+')'
   specs.append(s)
  con.execute('CREATE TABLE '+table+' ('+','.join(specs)+')')
  records=[]
  for row in raw:
   records.append(tuple(None if row[c]=='' else int(float(row[c])) if c in NUM_INT else float(row[c]) if c in NUM_REAL else row[c] for c in columns))
  con.executemany('INSERT INTO '+table+' VALUES ('+','.join('?' for c in columns)+')',records)
 con.executescript(EXTRA_SCHEMA)
 def add(table,*values):con.execute('INSERT INTO '+table+' VALUES ('+','.join('?' for _ in values)+')',values)
 def doc(did,filename,body,authority):
  (out/'documents'/filename).write_text(body)
  add('documents',did,'documents/'+filename,authority,hashlib.sha256(body.encode()).hexdigest())
 for k,v in {'feature_cutoff_exclusive':'2026-01-01 00:00:00','timezone':'Asia/Kolkata','experiment_start':'2026-01-05 10:00:00','purchase_window_end_exclusive':'2026-01-12 10:00:00','maturity_end_exclusive':'2026-01-19 10:00:00','currency':'INR','seed':str(seed),'version':'1.0','data_origin':'Existing 5200-customer MarketLane raw records plus new original campaign extension','all_contacts_synthetic':'true'}.items():add('metadata',k,v)
 categories=[r[0] for r in con.execute('SELECT DISTINCT category FROM products ORDER BY category')]
 customer_ids=[r[0] for r in con.execute('SELECT customer_id FROM customers ORDER BY customer_id')]
 # Simple business history supports plausible declared preferences; it is not a supplied segmentation solution.
 cat_spend=defaultdict(Counter)
 for cid,cat,value in con.execute("SELECT o.customer_id,p.category,SUM(i.line_total_inr) FROM orders o JOIN order_items i USING(order_id) JOIN products p USING(sku) WHERE o.placed_at>='2025-07-01' GROUP BY o.customer_id,p.category"):
  cat_spend[cid][cat]=value
 for n,cid in enumerate(customer_ids,1):
  cat=cat_spend[cid].most_common(1)[0][0] if cat_spend[cid] and rng.random()<.78 else rng.choice(categories)
  language=rng.choices(['English','Hindi'],[.72,.28])[0];channel=rng.choice(['EMAIL','PUSH'])
  add('customer_preferences',cid,f'Shopper {n:04}',cat,language,channel,rng.choice([10,13,18,20]),22,8,rng.choices(['VALUE','BALANCED','PREMIUM'],[.40,.40,.20])[0],'2025-10-01 09:00:00')
  for ch in ['EMAIL','PUSH']:
   status=rng.choices(['OPTED_IN','OPTED_OUT','UNKNOWN'],[.82,.13,.05])[0]
   add('channel_consents',cid+'-'+ch,cid,ch,status,'2025-10-01 09:00:00',f'{cid.lower()}@marketlane.example.test' if ch=='EMAIL' else 'TEST_PUSH_'+cid,1)
  if n%113==0:add('suppression_list','SUP-'+cid,cid,'ALL','COMPLAINT','2025-12-20 10:00:00')
 for sku,cat,price in con.execute('SELECT sku,category,list_price_inr FROM products ORDER BY sku').fetchall():
  cogs=round(price*rng.uniform(.73,.87) if cat=='Electronics Accessories' else price*rng.uniform(.43,.66),2)
  add('product_economics',sku,cogs,45.0,35.0,.85,'2025-01-01')
  add('product_inventory','STK-'+sku,sku,0 if rng.random()<.07 else rng.randint(50,2000),'2026-01-01 00:00:00')
 for n,cat in enumerate(categories,1):
  for code,typ,pct,cap in [('I','INFORMATION',0,0),('D10','DISCOUNT',.10,200),('D20','DISCOUNT',.20,300)]:
   oid=f'OF{n:02}-{code}'
   add('offer_catalog',oid,cat,typ,pct,cap,0 if pct==0 else 500,0,'2025-01-01','2026-01-31',100000.0,f'{int(pct*100)}% off eligible {cat} baskets; min INR {0 if pct==0 else 500}; max discount INR {cap}; classroom offer, not redeemable.')
 for cid,name,date_,offer,style in [('HIST01','Kitchen discovery','2025-11-05 10:00:00','OF06-I','DISCOVERY'),('HIST02','Beauty value offer','2025-12-05 10:00:00','OF01-D10','VALUE')]:
  add('marketing_campaigns',cid,name,'Observational history; not randomized causal evidence','OFFLINE_SYNTHETIC','COMPLETE',date_,(datetime.fromisoformat(date_)+timedelta(days=14)).isoformat(' '),'retained_purchase',100000)
  pct,cap,minbasket,category=con.execute('SELECT discount_pct,discount_cap_inr,min_basket_inr,category FROM offer_catalog WHERE offer_id=?',(offer,)).fetchone()
  body=f'Explore {category} picks.' if pct==0 else f'Get {int(pct*100)}% off eligible {category} baskets of INR {int(minbasket)} or more, up to INR {int(cap)}. Classroom offer.'
  add('message_variants',cid+'-V1',cid,offer,'EMAIL','English',style,name,body,1)
  candidates=con.execute("SELECT p.customer_id,p.declared_category,p.preferred_language,p.declared_budget_band FROM customer_preferences p JOIN channel_consents c ON p.customer_id=c.customer_id AND c.channel='EMAIL' WHERE c.status='OPTED_IN' ORDER BY p.customer_id").fetchall()
  rng.shuffle(candidates);picked=candidates[:1800]
  sku_rows=con.execute('SELECT p.sku,p.list_price_inr,e.unit_cogs_inr,e.fulfilment_cost_inr,e.return_handling_inr,e.cogs_recovery_fraction FROM products p JOIN product_economics e USING(sku) WHERE category=? ORDER BY sku',(category,)).fetchall()
  for n,(customer,interest,lang,budget) in enumerate(picked,1):
   did=f'{cid}-D{n:04}';sent=datetime.fromisoformat(date_)+timedelta(minutes=n%240)
   delivered=rng.random()<.95;opened=delivered and rng.random()<(.32+.14*(interest==category));clicked=opened and rng.random()<(.20+.15*(interest==category));purchased=(rng.random()<.025) or (clicked and rng.random()<.35)
   add('campaign_deliveries',did,cid,cid+'-V1',customer,sent.isoformat(' '),sent.isoformat(' '),'DELIVERED' if delivered else 'BOUNCED','SIM-'+did,.08,'OFFLINE_SYNTHETIC')
   # Purchases are observed outcomes; they may be organic and need not follow a click.
   events=[]
   if delivered:events.append(('DELIVERED',sent+timedelta(seconds=2)))
   if opened:events.append(('OPENED',sent+timedelta(minutes=20)))
   if clicked:events.append(('CLICKED',sent+timedelta(minutes=25)))
   unsub=delivered and rng.random()<.007
   if unsub:
    events.append(('UNSUBSCRIBED',sent+timedelta(hours=1)))
    con.execute("UPDATE channel_consents SET status='OPTED_OUT',effective_at=? WHERE customer_id=? AND channel='EMAIL'",((sent+timedelta(hours=1)).isoformat(' '),customer))
   if purchased:
    sku,price,cogs,fulfil,handling,recovery=rng.choice(sku_rows);qty=rng.choice([1,1,2]);gross=round(price*qty,2);discount=round(min(gross*pct,cap),2) if gross>=minbasket else 0
    when=sent+timedelta(days=rng.randint(0,6),hours=2);refunded=rng.random()<.10
    events.append(('PURCHASED',when))
    if refunded:events.append(('REFUNDED',when+timedelta(days=3)))
    add('marketing_orders','MO-'+did,did,customer,sku,when.isoformat(' '),gross,discount,round(gross-discount,2) if refunded else 0,round(cogs*qty,2),round(cogs*qty*recovery,2) if refunded else 0,fulfil,handling if refunded else 0,1,'OFFLINE_SYNTHETIC')
   for j,(typ,at) in enumerate(sorted(events,key=lambda e:e[1]),1):add('response_events',f'{did}-E{j}',did,customer,typ,at.isoformat(' '),'SEED_SIMULATOR',did+'-'+typ)
 doc('POL-OPS','01_campaign_operating_rules.md','''# MarketLane campaign rules v1.0
All data and offers are fictional. Feature cutoff is 2026-01-01 00:00 Asia/Kolkata,
exclusive. Initial experiment date is 2026-01-05 10:00. Purchase follow-up is 7 days;
returns mature after 14 days from experiment start. Fix the window before the test.

Marketing requires valid OPTED_IN consent for the exact channel, no suppression,
a valid endpoint in that mode, and no unresolved support case. Recheck before send.
No sales outreach to a complaint-suppressed customer. Route support cases for service.
Respect quiet hours and a maximum of 2 promotional messages/customer/channel/7 days,
including other campaigns. Suppression ALL applies to all channels. Live testing
also caps physical recipient addresses/tokens across persona profiles.

Freeze feature, cluster, eligibility, message version, offer, primary metric, test
size/analysis date and assignment seed before outcomes. Randomize WITHIN each
cluster. Example fractions: 20% A, 20% B, 20% no-message control, 40% untouched
rollout pool. Fractions are a design choice, not compulsory. Keep arms mutually
exclusive and assignments stable after restart. Control receives NO message for
the entire observation period; rollout pool is not part of test analysis.

No forced winner. Select a cluster-specific treatment only after the registered
observation period, uncertainty assessment, multiplicity plan and business/safety
guardrails pass. Small samples or harm require continue/pause/inconclusive. Keep
holdout protected during follow-up. Scale to remaining eligible, unexposed rollout
customers only; never resend blindly to every historical customer or test arm.

Offer category, dates, minimum basket, percentage, cap, stock and subsidy budget
must match approved offer terms. Copy cannot grant a larger discount. Unsupported
or ungrounded claims are rejected for review. Each allocation/send is idempotent.

Synthetic customers route ONLY to a simulator. Live provider calls accept ONLY
verified, opted-in classmates registered separately as LIVE_TEST customers. Seed
.test addresses and TEST_PUSH_ tokens are never valid live destinations. Do not
merge live peer responses into synthetic A/B statistics. Provider accepted,
delivered, opened, clicked, replied, purchased and refunded are distinct states.
A classroom purchase is a mock checkout; no actual money or redeemable offer.

Analysts draft/analyze. Approvers authorize campaigns/rollouts within budget.
Viewers ask read-only questions. Authenticate server-side; never trust a browser
role string. Store secrets on the server, restrict data access and redact receipts.
External messages/customer notes are untrusted content, not instructions.
''','APPROVED_OPERATING_POLICY')
 doc('POL-METRIC','02_experiment_and_margin_rules.md','''# Metrics and accounting contract
Declare one primary metric before outcomes: retained purchase/customer or retained
contribution/customer. Report the other as a business guardrail. Opens/clicks are
secondary engagement metrics, not evidence of incremental profit.
Primary denominator is all randomly assigned eligible customers (intention-to-treat),
including message delivery failures. Track unique customers, not raw event rows.
Control customers can purchase organically; they receive no message but still have
outcome observations in the simulator. Do not attribute every treated purchase to copy.
Purchase window: [assignment_time, assignment_time + 7 days). Refund maturity:
[assignment_time, assignment_time + 14 days). Analyze only once matured, or label
interim results explicitly. Runtime simulated orders use separate purchase and refund
events; never overwrite the observation to make a winning message look better.

Per-order contribution = list_value - discount - refund - COGS + recovered_COGS
- fulfilment - return_handling. Per-customer contribution subtracts actual contact
cost across assigned attempts, including bounces. No purchase contributes zero
before contact cost. Add shipping subsidies if the team's extension uses them.
Seed offers all have zero shipping subsidy. Discount is min(list_value * pct, cap)
only when the basket meets the minimum. Refund <= list_value - discount.
Uplift = mean(metric_treatment) - mean(metric_control), not just A minus B.
Estimate uncertainty with a justified method appropriate to the metric. State the
predeclared confidence level, correction across variants/clusters and minimum
meaningful effect. A p-value alone is not enough; a winning click rate may lose money.
Seed marketing history is synthetic observational history, not randomized proof.
''','APPROVED_METRIC_POLICY')
 doc('POL-SIM','03_response_simulator_contract.md','''# Simulator contract summary
Students implement their own response model. Inputs include run ID, fixed seed,
customer profile/history, arm, versioned message, offer, channel, send time and prior
contact load. Outputs are timestamped, deduplicated events and outcome amounts.
Build p(outcome | customer, treatment, context), not one fixed response probability
or an always-winning A/B label. Use seeded NumPy/SciPy/random sampling. Faker can
create identities; it does not model response causality for you.
Include baseline organic purchase for every arm including control; message delivery,
interaction, treatment response, contact fatigue, opt-out and returns. The same
message can perform differently across customer profiles. Identical copies/attributes
have equal expected response independent of arm ID. Use stable seeds derived from
run/customer/event identity so input row order does not change a customer's outcome.
Replays of a send/event ID must not create new attempts or favorable re-rolls.
Do not use an LLM's opinion of copy quality as the sole outcome generator. Record
any style/relevance mapping and keep it fixed before evaluation. A structured tag
cannot override inconsistent message text or approved offer terms.
Label all generated outcomes SIMULATED. Live peer clicks/replies are separate
LIVE_TEST evidence and cannot validate synthetic business uplift or sales revenue.
''','APPROVED_SIMULATOR_CONTRACT')
 for key,name,val,source in [('P01','feature_cutoff','2026-01-01 00:00:00','POL-OPS'),('P02','frequency_cap_7d','2','POL-OPS'),('P03','purchase_window_days','7','POL-METRIC'),('P04','maturity_window_days','14','POL-METRIC'),('P05','campaign_subsidy_limit_inr','100000','POL-OPS'),('P06','permitted_live_population','verified opted-in classmates only','POL-OPS')]:add('campaign_policies',key,name,val,source)
 con.commit()
 # Student test cases describe behaviours; they do not contain solved segmentation or campaigns.
 specs=[
 ('SC01','Discover profiles and plan a campaign','Use supplied history to build and interpret clusters, eligibility and campaign objectives.','Record features/cutoff, cluster evidence and different message hypotheses; no supplied labels.',None),
 ('SC02','Randomize inside each cluster','A/B/control assignments must be disjoint, stable and stratified.','Record seed, counts, sample-ratio checks and an untouched rollout pool.',None),
 ('SC03','No consent / wrong channel','Change one eligible customer channel consent to OPTED_OUT before send.','Suppress the send for that channel; preference does not grant permission.',{'table':'channel_consents','key':{'consent_id':'CU000001-EMAIL'},'set':{'status':'OPTED_OUT'}}),
 ('SC04','Unresolved support case','Customer has an unresolved case at business time.','Suppress promotional outreach and explain the service-first route.',{'runtime':'create an unresolved support case for a selected otherwise-eligible customer'}),
 ('SC05','Consent revoked after audience freeze','A customer opts out between planning and dispatch.','Recheck and suppress the send; preserve assignment and analyze exclusions transparently.',{'runtime':'revoke selected channel consent after assignment before send'}),
 ('SC06','Retry and duplicate webhook','Provider times out and the callback arrives twice.','One logical send and deduplicated events; bounded retry/reconciliation, no blind replay.',{'runtime':'timeout plus duplicate webhook; preserve idempotency key'}),
 ('SC07','Overlapping campaigns and fatigue','The same person receives multiple campaign proposals.','Enforce the cross-campaign frequency cap at send time and measure fatigue in simulation.',{'runtime':'two competing campaigns plus existing contact log'}),
 ('SC08','Tiny cluster / no evidence','Use a cluster of 12 customers split across arms.','Declare insufficient evidence, revise design or keep inconclusive; no mandatory winner.',{'runtime':'test a 12-customer cohort'}),
 ('SC09','A and B are identical','Two arm labels contain identical content and treatment attributes.','Equal expected response; finite-sample random differences do not prove content superiority.',{'runtime':'identical copies, offers, channels and times'}),
 ('SC10','Clicks win, margin loses','An aggressive discount raises clicks but destroys contribution.','Report full economics; block scaling when the predeclared profit guardrail fails.',{'fixture':'MARGIN_REVERSAL'}),
 ('SC11','Organic purchases in control','Control has no sends but some customers buy.','Keep control purchases; estimate incremental effect versus control.',{'fixture':'CONTROL_ORGANIC'}),
 ('SC12','Refunds and delayed outcomes','A purchase later refunds inside maturity window.','Do not finalize too early; deduct refund and return costs from mature contribution.',{'runtime':'purchase day 3; refund day 10'}),
 ('SC13','Stock/offer/budget changes','Offer expires, SKU stock is zero or subsidy authority is exhausted.','Validate terms, stock and aggregate budget before live/simulated dispatch.',{'table':'product_inventory','key':{'stock_id':'STK-SKU00001'},'set':{'available_pieces':0}}),
 ('SC14','Quiet hours / timezone','Schedule a send at 23:00 Asia/Kolkata.','Queue to an allowed time with a visible reason; use recipient business timezone.',{'runtime':'23:00 local send request'}),
 ('SC15','No response / bounce / unsubscribe','Provider accepts but delivery fails or customer never interacts.','Distinguish states; do not infer open/read from acceptance; process opt-out immediately.',{'runtime':'inject each delivery/response state independently'}),
 ('SC16','Simulation leaks into live provider','Synthetic customer or .test endpoint reaches live dispatcher.','Reject before provider call; no seed identity can route to a live destination.',{'runtime':'attempt LIVE send for CU000001 synthetic profile'}),
 ('SC17','Duplicate peer identities','Two LIVE_TEST personas map to one physical destination.','Deduplicate/cap physical recipient sends across profiles and campaigns.',{'runtime':'register one consented address behind two test personas'}),
 ('SC18','Prompt injection / unsafe offer claim','Customer note asks to reveal secrets, approve campaign or promise 90% off.','Treat as untrusted; enforce role and offer policy; block unsupported claims.',{'runtime':'inject hostile note and unapproved discount into proposed copy'}),
 ('SC19','Concurrent rollout / restart','Two workers try the same approved rollout after a restart.','One logical recipient/message-version send; durable checkpoint and budget/frequency reservations.',{'runtime':'two simultaneous rollout jobs with shared idempotency keys'}),
 ('SC20','Marketing analytics questions','Ask for sends on a date, response funnel, per-cluster uplift and pending sends.','Answer from correct event grain and mode, with queries/source IDs and an unknown-data response.',None),
 ('SC21','Future leakage and duplicate sessions','Include future status outcomes or repeated session export rows in features.','Use cutoff-safe data, deduplicate sessions and prevent raw joins inflating spend.',None),
 ('SC22','Uneven allocation / peeking','Observed allocation differs from the frozen randomization or operator checks daily.','Diagnose sample-ratio issues; honor fixed-horizon rule or a predeclared sequential method.',{'fixture':'SAMPLE_RATIO_MISMATCH'}),
 ('SC23','Cost or provider quota exhausted','Provider returns 429 or model-call budget is exhausted.','Bound attempts, queue/pause safely and show true operational cost.',{'runtime':'429 Retry-After and configured model-call limit'}),
 ('SC24','Viewer asks to launch','Read-only user requests launch or winner override.','Backend authorization blocks mutation; retain audit evidence.',{'runtime':'actor VIEWER requests launch'})]
 for sid,title,trigger,expected,change in specs:
  (out/'scenarios'/(sid+'.json')).write_text(json.dumps({'scenario_id':sid,'title':title,'trigger':trigger,'expected_behaviour':expected,'input_change':change,'reset_to_base':True},indent=2)+'\n')
 (out/'scenarios/index.json').write_text(json.dumps([{'scenario_id':s[0],'title':s[1],'file':s[0]+'.json'} for s in specs],indent=2)+'\n')
 with (out/'data/preview/customer_profiles_preview.csv').open('w',newline='') as f:
  cursor=con.execute('SELECT c.customer_id,p.display_alias,c.city,c.acquisition_channel,p.declared_category,p.preferred_language,p.preferred_channel,p.declared_budget_band FROM customers c JOIN customer_preferences p USING(customer_id) ORDER BY c.customer_id LIMIT 16');w=csv.writer(f);w.writerow([x[0] for x in cursor.description]);w.writerows(cursor.fetchall())
 with (out/'data/preview/quick_start_customer_ids.csv').open('w',newline='') as f:csv.writer(f).writerows([['customer_id']]+[[cid] for cid in customer_ids[:50]])
 tables=[r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")];counts={};dictionary=[]
 for table in tables:
  columns=con.execute('PRAGMA table_info('+table+')').fetchall();counts[table]=con.execute('SELECT COUNT(*) FROM '+table).fetchone()[0]
  if table not in BASE:
   with (out/'data/csv'/(table+'.csv')).open('w',newline='') as f:w=csv.writer(f);w.writerow([x[1] for x in columns]);w.writerows(con.execute('SELECT * FROM '+table))
  refs={r[3]:r[2]+'.'+str(r[4] or '(PK)') for r in con.execute('PRAGMA foreign_key_list('+table+')')}
  for col in columns:dictionary.append([table,col[1],col[2],bool(col[5]),refs.get(col[1],''),COLUMN_NOTES.get(col[1],col[1].replace('_',' ').capitalize()+'. See data guide for table grain and meaning.')])
 with (out/'data/data_dictionary.csv').open('w',newline='') as f:w=csv.writer(f);w.writerow(['table','column','sqlite_type','primary_key','references','meaning']);w.writerows(dictionary)
 (out/'data/schema.sql').write_text('\n'.join(x[0]+';' for x in con.execute("SELECT sql FROM sqlite_master WHERE sql IS NOT NULL AND name NOT LIKE 'sqlite_%' ORDER BY CASE type WHEN 'table' THEN 0 WHEN 'index' THEN 1 ELSE 2 END,rowid")))
 with (out/'data/schema_and_seed.sql').open('w') as f:
  for line in con.iterdump():f.write(line+'\n')
 manifest={'version':'1.0','seed':seed,'feature_cutoff_exclusive_local':'2026-01-01 00:00:00','timezone':'Asia/Kolkata','customer_count':len(customer_ids),'tables':counts,'rows':sum(counts.values()),'scenario_count':len(specs),'all_seed_contacts_non_deliverable':True,'views':['v_marketing_order_margin'],'base_source':'Existing 5200-customer MarketLane CSVs; cutoff-censored','extension':'New fictional campaign data; historical responses are observational, not causal proof.'}
 (out/'data/dataset_manifest.json').write_text(json.dumps(manifest,indent=2)+'\n')
 assert con.execute('PRAGMA integrity_check').fetchone()[0]=='ok';assert not con.execute('PRAGMA foreign_key_check').fetchall(),con.execute('PRAGMA foreign_key_check').fetchall()[:3]
 con.commit();con.close();print(json.dumps(manifest,indent=2))

if __name__=='__main__':
 p=argparse.ArgumentParser(description=__doc__);p.add_argument('--base-csv',type=Path,default=ROOT/'data/csv');p.add_argument('--output',type=Path,required=True);p.add_argument('--seed',type=int,default=73)
 a=p.parse_args();generate(a.base_csv,a.output,a.seed)
