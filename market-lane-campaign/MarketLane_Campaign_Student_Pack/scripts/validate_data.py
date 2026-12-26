#!/usr/bin/env python3
"""Validate supplied INPUTS. This does not test any student's runtime application."""
import csv,hashlib,json,sqlite3
from pathlib import Path
from datetime import datetime

ROOT=Path(__file__).resolve().parents[1]

def validate(root=ROOT,reconstruct=True):
    root=Path(root);db=root/'data/marketlane_campaigns.db'
    c=sqlite3.connect(db.resolve().as_uri()+'?mode=ro',uri=True)
    assert c.execute('PRAGMA integrity_check').fetchone()[0]=='ok'
    assert not c.execute('PRAGMA foreign_key_check').fetchall()
    manifest=json.loads((root/'data/dataset_manifest.json').read_text());tables=[r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")]
    assert set(tables)==set(manifest['tables']) and len(tables)==24
    columns_expected=set()
    for table in tables:
        cols=c.execute('PRAGMA table_info('+table+')').fetchall()
        columns_expected|={(table,col[1]) for col in cols}
        assert c.execute('SELECT COUNT(*) FROM '+table).fetchone()[0]==manifest['tables'][table]
        with (root/'data/csv'/(table+'.csv')).open(newline='') as f:
            rows=csv.reader(f);assert next(rows)==[col[1] for col in cols]
            cursor=c.execute('SELECT * FROM '+table)
            count=0
            for row in rows:
                record=cursor.fetchone();assert record is not None,table
                for text,value,col in zip(row,record,cols):
                    if value is None:assert text=='',(table,col[1],text)
                    elif col[2] in ['REAL','INTEGER']:assert float(text)==float(value),(table,col[1],text,value)
                    else:assert text==str(value),(table,col[1],text,value)
                count+=1
            assert cursor.fetchone() is None and count==manifest['tables'][table]
    dictionary=list(csv.DictReader((root/'data/data_dictionary.csv').open()))
    assert {(r['table'],r['column']) for r in dictionary}==columns_expected
    assert len(dictionary)==len(columns_expected) and all(r['meaning'] for r in dictionary)
    for path,digest in c.execute('SELECT relative_path,sha256 FROM documents'):
        target=(root/path).resolve();assert target.is_relative_to(root.resolve())
        assert hashlib.sha256(target.read_bytes()).hexdigest()==digest
    assert not c.execute('SELECT policy_id FROM campaign_policies WHERE source_doc_id NOT IN (SELECT doc_id FROM documents)').fetchall()
    cutoff='2026-01-01 00:00:00'
    date_fields={'orders':['placed_at','status_updated_at'],'customers':['registered_at'],'app_sessions':['started_at'],'support_tickets':['opened_at','resolved_at'],'customer_feedback':['submitted_at'],'service_outreach':['contacted_at'],'deliveries':['shipped_at','delivered_at'],'campaign_deliveries':['assigned_at','sent_at'],'response_events':['event_time'],'marketing_orders':['placed_at']}
    for table,columns in date_fields.items():
        for col in columns:assert c.execute('SELECT COUNT(*) FROM '+table+' WHERE "'+col+'">=?',(cutoff,)).fetchone()[0]==0,(table,col)
    assert c.execute('SELECT COUNT(*)-COUNT(DISTINCT session_id) FROM app_sessions').fetchone()[0]==372
    assert c.execute("SELECT COUNT(*) FROM orders WHERE order_status='UNKNOWN_ASOF'").fetchone()[0]==553
    assert not c.execute("SELECT consent_id FROM channel_consents WHERE synthetic<>1 OR (channel='EMAIL' AND endpoint_alias NOT LIKE '%.test') OR (channel='PUSH' AND endpoint_alias NOT LIKE 'TEST_PUSH_%')").fetchall()
    assert not c.execute("SELECT delivery_id FROM campaign_deliveries WHERE mode<>'OFFLINE_SYNTHETIC' OR provider_request_id NOT LIKE 'SIM-%'").fetchall()
    assert not c.execute('SELECT marketing_order_id FROM marketing_orders WHERE discount_inr<0 OR refund_inr<0 OR refund_inr>list_value_inr-discount_inr+0.001 OR cogs_recovered_inr>cogs_inr').fetchall()
    # Every interaction has the same customer as its delivery context and no pre-send timestamp.
    assert not c.execute('SELECT e.event_id FROM response_events e JOIN campaign_deliveries d USING(delivery_id) WHERE e.customer_id<>d.customer_id OR e.event_time<d.sent_at').fetchall()
    # Returned purchase records have a matching refund event; unique keys prevent duplicate seed events.
    assert not c.execute("SELECT m.marketing_order_id FROM marketing_orders m WHERE m.refund_inr>0 AND NOT EXISTS (SELECT 1 FROM response_events e WHERE e.delivery_id=m.delivery_id AND e.event_type='REFUNDED')").fetchall()
    if reconstruct:
        restored=sqlite3.connect(':memory:');restored.executescript((root/'data/schema_and_seed.sql').read_text())
        for table in tables:
            one=c.execute('SELECT * FROM '+table);two=restored.execute('SELECT * FROM '+table)
            while True:
                a=one.fetchmany(10000);b=two.fetchmany(10000);assert a==b,table
                if not a:break
        assert restored.execute('PRAGMA integrity_check').fetchone()[0]=='ok';restored.close()
    c.close()
    result={'status':'PASS','scope':'Packaged input integrity, SQL/CSV parity, schema/dictionary, source references, cutoff, synthetic mode/contacts and seed economic/event consistency. Not student application validation.','tables':len(tables),'rows':manifest['rows'],'columns':len(columns_expected),'customers':manifest['customer_count'],'sql_reconstruction':'PASS' if reconstruct else 'SKIPPED'}
    print(json.dumps(result,indent=2));return result

if __name__=='__main__':validate()
