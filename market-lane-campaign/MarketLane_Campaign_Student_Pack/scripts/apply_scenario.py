#!/usr/bin/env python3
"""Apply a static scenario change to a FRESH database copy.

Runtime scenarios only return instructions for your own application/test harness.
This utility cannot prove that a student's runtime handles the scenario correctly.
"""
import argparse,json,sqlite3,shutil
from pathlib import Path

def apply(base,scenario,output):
    base,scenario,output=map(Path,(base,scenario,output))
    if base.resolve()==output.resolve() or output.exists():raise ValueError('Use a fresh output path separate from the base.')
    spec=json.loads(scenario.read_text());output.parent.mkdir(parents=True,exist_ok=True);shutil.copyfile(base,output)
    patch=spec['input_change'];count=0
    try:
        con=sqlite3.connect(output);con.execute('PRAGMA foreign_keys=ON')
        if patch and 'table' in patch:
            table=patch['table'];tables={r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            if table not in tables:raise ValueError('Unknown table')
            columns={r[1] for r in con.execute('PRAGMA table_info('+table+')')};keys=patch['key'];values=patch['set']
            if not keys or not values or not (keys.keys()|values.keys())<=columns:raise ValueError('Invalid columns')
            where=' AND '.join('"'+k+'"=?' for k in keys)
            if con.execute('SELECT COUNT(*) FROM "'+table+'" WHERE '+where,list(keys.values())).fetchone()[0]!=1:raise ValueError('Expected one target')
            with con:
                con.execute('UPDATE "'+table+'" SET '+','.join('"'+k+'"=?' for k in values)+' WHERE '+where,list(values.values())+list(keys.values()))
                assert not con.execute('PRAGMA foreign_key_check').fetchall()
            count=1
        con.close()
    except Exception:
        if 'con' in locals():con.close()
        output.unlink(missing_ok=True);raise
    print(json.dumps({'scenario_id':spec['scenario_id'],'database':str(output),'static_patches_applied':count,'input_change':patch,'note':'Implement runtime/fixture instructions in your own harness; no outcome is asserted.'},indent=2))

if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--base',required=True,type=Path);p.add_argument('--scenario',required=True,type=Path);p.add_argument('--output',required=True,type=Path)
    a=p.parse_args();apply(a.base,a.scenario,a.output)
