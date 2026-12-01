"""Check a disposable ledger before and after a read-only browser run."""
from hashlib import sha256
import json
from pathlib import Path
import subprocess
import sys
from bank_sessions import balances

def snapshot():
    tables=("bill_payments","merchant_payments","transactions")
    values=balances().decode().strip().split("|")
    if len(values)!=4 or not values[0]:
        raise ValueError("Expected fixture balance and three ledger counts")
    snapshot={"customer_balance":values[0]}
    for name,count in zip(tables,values[1:]):
        sql="SELECT COALESCE(jsonb_agg(to_jsonb(t) ORDER BY to_jsonb(t)::text),'[]'::jsonb)::text FROM "+name+" AS t"
        raw=subprocess.check_output(["docker","exec","db","psql","-v","ON_ERROR_STOP=1","-At","-U","postgres","-d","vulnerable_bank","-c",sql])
        snapshot[name]={"count":int(count),"digest":sha256(raw).hexdigest()}
    return snapshot

if __name__=="__main__":
    action, private_path, *output=sys.argv[1:]
    path=Path(private_path)
    if action=="before":
        path.write_text(json.dumps(snapshot()))
    elif action=="after":
        before=json.loads(path.read_text())
        after=snapshot()
        same={k:(after[k]==v) for k,v in before.items()}
        if len(output)!=1:
            raise ValueError("Result path required")
        dest=Path(output[0])
        dest.parent.mkdir(parents=True,exist_ok=True)
        dest.write_text(json.dumps({"unchanged":all(same.values()),"checks":same},indent=2))
        if not all(same.values()):
            raise SystemExit("Ledger check failed")
    else:
        raise ValueError("Unknown command")
