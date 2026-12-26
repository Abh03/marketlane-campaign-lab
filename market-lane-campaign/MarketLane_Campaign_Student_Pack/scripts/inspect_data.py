#!/usr/bin/env python3
"""Read-only input inventory. Does not perform clustering or experiment analysis."""
import argparse,json,sqlite3
from pathlib import Path

if __name__=='__main__':
    root=Path(__file__).resolve().parents[1]
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--db',type=Path,default=root/'data/marketlane_campaigns.db');a=p.parse_args()
    c=sqlite3.connect(a.db.resolve().as_uri()+'?mode=ro',uri=True)
    tables=[r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")]
    print(json.dumps({'integrity':c.execute('PRAGMA integrity_check').fetchone()[0],'foreign_key_violations':c.execute('PRAGMA foreign_key_check').fetchall(),'metadata':dict(c.execute('SELECT * FROM metadata')),'rows':{t:c.execute('SELECT COUNT(*) FROM '+t).fetchone()[0] for t in tables}},indent=2));c.close()
