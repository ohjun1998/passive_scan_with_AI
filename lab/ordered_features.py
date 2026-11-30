from datetime import datetime, timezone
from hashlib import sha256
import json
import os
import bank_sessions
from pathlib import Path
from tempfile import TemporaryDirectory
import sys

root=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(root))
import feature_walk
from report_dashboard import read_dashboard, write_dashboard

app=sys.argv[1]
profile=feature_walk.catalog(root/'feature-catalogs'/(app+'.json'))
raw=(root/'lab/subscription-order.json').read_bytes()
order=json.loads(raw)[app]
new_journeys=['bill-form','biller-list','bill-history','merchant-history'] if app=='vulnbank' else []
order=order+new_journeys
features={f['id']:f for f in profile['features']}
assert order[0]=='home' and len(order)==len(features) and set(order)==set(features)
profile['features']=[features[k] for k in order]
started=datetime.now(timezone.utc).isoformat(timespec='seconds')
with TemporaryDirectory() as tmp:
    path=Path(tmp)/'approved.json';path.write_text(json.dumps(profile),encoding='utf-8')
    if app=='vulnbank':
        session_file=Path(tmp)/'sessions.json'
        bank_sessions.prepare(session_file)
        before=bank_sessions.balances()
        os.environ['PASSIVE_QA_SESSIONS']=str(session_file)
    report=feature_walk.run(path,root/'results',provider='catalog')
runs=read_dashboard(report);w=runs[0]['featureWalk']
if app=='vulnbank':
    assert before==bank_sessions.balances(), 'Ledger state changed'
    w['ledger_verified']=True
assert [f['id'] for f in w['features']]==order
w['started']=started;w['finished']=datetime.now(timezone.utc).isoformat(timespec='seconds')
w['planning']={'source':'이전 ChatGPT 실행 순서 재사용 · 신규 역할 조회는 등록 순서','model':'gpt-6.2-sol','effort':'ultra','order':order,'fixed_additions':new_journeys,'plan_sha256':sha256(raw).hexdigest()}
write_dashboard(report,runs)
