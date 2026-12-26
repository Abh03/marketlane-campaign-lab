#!/usr/bin/env python3
"""Create a small relational practice copy. Not adequate for proving A/B uplift."""
import argparse,csv,sqlite3
from pathlib import Path

def make(db,ids_csv,output):
    db,ids_csv,output=map(Path,(db,ids_csv,output))
    if output.exists() or output.resolve()==db.resolve():raise ValueError('Use a fresh output path.')
    with ids_csv.open(newline='') as f:ids=[r['customer_id'] for r in csv.DictReader(f)]
    if not ids or len(set(ids))!=len(ids):raise ValueError('Need non-empty unique customer IDs.')
    source=sqlite3.connect(db.resolve().as_uri()+'?mode=ro',uri=True)
    known={r[0] for r in source.execute('SELECT customer_id FROM customers')}
    if not set(ids)<=known:raise ValueError('Unknown customer ID')
    output.parent.mkdir(parents=True,exist_ok=True);target=sqlite3.connect(output);source.backup(target);source.close()
    target.execute('PRAGMA foreign_keys=OFF')
    mark=','.join('?' for _ in ids)
    with target:
        for table in ['marketing_orders','response_events','campaign_deliveries','customer_feedback','support_tickets','app_sessions','service_outreach','customer_preferences','channel_consents','suppression_list']:
            target.execute('DELETE FROM '+table+' WHERE customer_id NOT IN ('+mark+')',ids)
        for table in ['order_items','deliveries']:
            target.execute('DELETE FROM '+table+' WHERE order_id IN (SELECT order_id FROM orders WHERE customer_id NOT IN ('+mark+'))',ids)
        target.execute('DELETE FROM orders WHERE customer_id NOT IN ('+mark+')',ids)
        target.execute('DELETE FROM customers WHERE customer_id NOT IN ('+mark+')',ids)
        target.execute("INSERT INTO metadata VALUES ('sample_warning','Small practice subset; not sufficient evidence for production/cluster A/B claims.')")
        assert not target.execute('PRAGMA foreign_key_check').fetchall()
    target.execute('VACUUM');assert target.execute('PRAGMA integrity_check').fetchone()[0]=='ok';target.close()
    print(f'Created {len(ids)}-customer sample: {output}')

if __name__=='__main__':
    root=Path(__file__).resolve().parents[1]
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--db',type=Path,default=root/'data/marketlane_campaigns.db');p.add_argument('--ids',type=Path,default=root/'data/preview/quick_start_customer_ids.csv');p.add_argument('--output',type=Path,required=True)
    a=p.parse_args();make(a.db,a.ids,a.output)
