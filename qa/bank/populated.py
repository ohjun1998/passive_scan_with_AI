"""Seed two historical display fixtures in the isolated VulnBank QA database.

Schema and read paths are from Commando-X/vuln-bank
4bb7cd5f46921959f034455e5615782481966177:
database.py (bill_payments, merchant_payments, billers), app.py
(get_payment_history), merchant_payments.py (list_merchant_payments).
"""
import subprocess


SQL = """
BEGIN;
LOCK TABLE bill_payments, merchant_payments IN SHARE ROW EXCLUSIVE MODE;
DO $fixture$
DECLARE
  fixture_customer integer;
  fixture_merchant integer;
  fixture_biller integer;
BEGIN
  SELECT id INTO STRICT fixture_customer FROM users
    WHERE username = 'CoverageCustomer' AND account_number = '9910000001';
  SELECT id INTO STRICT fixture_merchant FROM merchants
    WHERE email = 'coverage@example.test' AND name = 'Coverage Merchant';
  SELECT min(b.id) INTO fixture_biller FROM billers b
    JOIN bill_categories c ON c.id = b.category_id
    WHERE b.name = 'City Water' AND c.name = 'Utilities';
  IF fixture_biller IS NULL THEN RAISE EXCEPTION 'missing QA biller'; END IF;

  INSERT INTO bill_payments
    (user_id, biller_id, amount, payment_method, reference_number, status, created_at, processed_at, description)
    SELECT fixture_customer, fixture_biller, 12.50, 'balance', 'QA-HISTORY-BILL-01', 'completed',
           timestamp '2020-01-15 10:00:00', timestamp '2020-01-15 10:00:00', 'Synthetic historical bill fixture'
    WHERE NOT EXISTS (
      SELECT 1 FROM bill_payments WHERE user_id = fixture_customer AND reference_number = 'QA-HISTORY-BILL-01'
    );
  INSERT INTO merchant_payments (merchant_id, amount, currency, status, merchant_order_id, created_at)
    SELECT fixture_merchant, 8.25, 'USD', 'completed', 'QA-HISTORY-ORDER-01', timestamp '2020-01-15 10:00:00'
    WHERE NOT EXISTS (
      SELECT 1 FROM merchant_payments WHERE merchant_id = fixture_merchant AND merchant_order_id = 'QA-HISTORY-ORDER-01'
    );

  IF (SELECT count(*) FROM bill_payments
      WHERE user_id = fixture_customer AND reference_number = 'QA-HISTORY-BILL-01' AND biller_id = fixture_biller
        AND amount = 12.50 AND payment_method = 'balance' AND status = 'completed' AND card_id IS NULL) <> 1 OR
     (SELECT count(*) FROM merchant_payments
      WHERE merchant_id = fixture_merchant AND merchant_order_id = 'QA-HISTORY-ORDER-01'
        AND amount = 8.25 AND currency = 'USD' AND status = 'completed' AND card_id IS NULL) <> 1 THEN
    RAISE EXCEPTION 'inconsistent QA history fixture';
  END IF;
END;
$fixture$;
COMMIT;
"""


def main():
    command = ["docker", "exec", "-i", "db", "psql", "-X", "-q", "-v", "ON_ERROR_STOP=1",
               "-U", "postgres", "-d", "vulnerable_bank"]
    result = subprocess.run(command, input=SQL, text=True, capture_output=True, timeout=30)
    if result.returncode:
        raise SystemExit("Disposable database seed failed; check fixture identity setup and pinned schema.")
    print("Synthetic QA history ready: one historical customer bill and one merchant order.")


if __name__ == "__main__":
    main()
