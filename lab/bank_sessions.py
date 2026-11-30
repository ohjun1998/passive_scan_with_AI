"""Prepare two synthetic identities in this run's disposable PostgreSQL fixture."""
import json
import os
from pathlib import Path
import secrets
import subprocess
from urllib.request import Request, build_opener, ProxyHandler

def prepare(destination):
    password = secrets.token_hex(24)
    merchant_key = secrets.token_hex(20)
    # Only these generated hexadecimal values enter SQL; this CI fixture starts with a new DB.
    sql = f"""
    BEGIN;
    INSERT INTO users(username,password,account_number) VALUES ('CoverageCustomer','{password}','9910000001');
    INSERT INTO merchants(name,email,password,api_key) VALUES ('Coverage Merchant','coverage@example.test','{password}','{merchant_key}');
    COMMIT;
    """
    subprocess.run(['docker','exec','-i','db','psql','-v','ON_ERROR_STOP=1','-U','postgres','-d','vulnerable_bank'],
                   input=sql,text=True,check=True,capture_output=True)
    opener=build_opener(ProxyHandler({}))
    def sign_in(path,payload):
        req=Request('http://127.0.0.1:24804'+path,data=json.dumps(payload).encode(),headers={'Content-Type':'application/json'})
        with opener.open(req,timeout=12) as r:
            data=json.load(r)
        if data.get('status')!='success' or not data.get('token'):
            raise RuntimeError('Fixture sign-in failed')
        return data['token']
    sessions={'customer':sign_in('/login',{'username':'CoverageCustomer','password':password}),
              'merchant':sign_in('/api/v1/merchants/login',{'email':'coverage@example.test','password':password})}
    with os.fdopen(os.open(destination,os.O_CREAT|os.O_EXCL|os.O_WRONLY,0o600),'w') as f:
        json.dump({'origin':'http://vulnbank.localhost:24804','roles':sessions},f)


def balances():
    # Compare ledger state before and after the readonly journeys. Do not export account data.
    query="""SELECT (SELECT balance FROM users WHERE username='CoverageCustomer'),
    (SELECT count(*) FROM bill_payments), (SELECT count(*) FROM merchant_payments),
    (SELECT count(*) FROM transactions)"""
    return subprocess.check_output(['docker','exec','db','psql','-At','-U','postgres','-d','vulnerable_bank','-c',query])
