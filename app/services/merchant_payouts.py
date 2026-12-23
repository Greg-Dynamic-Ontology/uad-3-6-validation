"""Reconcile merchant deposits without mutating customer entitlements."""
import json
import sqlite3
from contextlib import closing
from datetime import datetime, timezone

from rdflib import Literal, RDF

from app.services.validation_credits import _FIN, _financial_resource


def _arrangement(db, scope, payout):
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='merchant_payout_arrangements'").fetchone():
        raise ValueError("Missing payout arrangement")
    row = db.execute("""
        SELECT document FROM merchant_payout_arrangements WHERE environment=? AND merchant=?
    """, scope).fetchone()
    arrangement = json.loads(row[0]) if row else {}
    if (arrangement.get("status") != "confirmed" or arrangement.get("provider") != "stripe"
            or arrangement.get("destination_id") != payout["destination_id"]
            or arrangement.get("currency") != payout["currency"]):
        raise ValueError("Unconfirmed destination")


def _summarize(db, payout, rows):
    charges = {r["id"]: r for r in rows if r["type"] == "charge"}
    matches = {}
    issues = []
    if charges and db.execute("SELECT 1 FROM sqlite_master WHERE name='credit_purchases'").fetchone():
        for doc, in db.execute("""
            SELECT document FROM credit_purchases
            WHERE json_extract(document,'$.merchant_environment')=?
              AND json_extract(document,'$.merchant_account_id')=?
              AND json_extract(document,'$.status')='paid'
        """, (payout["merchant_environment"], payout["merchant_account_id"])):
            purchase = json.loads(doc)
            settlement = purchase.get("merchant_settlement") or {}
            key = settlement.get("balance_transaction_id")
            if key not in charges:
                continue
            charge = charges[key]
            expected = dict(charge_id=charge["source"], gross_cents=charge["amount"],
                            fee_cents=charge["fee"], net_cents=charge["net"],
                            currency=payout["currency"], payment_id=purchase["payment_id"])
            if not expected.items() <= settlement.items() or key in matches:
                issues.append(key)
            else:
                matches[key] = purchase["purchase_id"]
    issues.extend(sorted(charges.keys() - matches.keys()))
    gross = fees = refunds = adjustments = net = 0
    for row in rows:
        kind, amount = row["type"], row["amount"]
        fees += row["fee"]
        net += row["net"]
        if kind == "charge":
            gross += amount
        elif kind == "refund":
            refunds -= amount
        elif kind == "adjustment":
            adjustments += amount
        else:
            issues.append(row["id"])
    difference = payout["payout_cents"] - net
    return dict(**payout, gross_cents=gross, fee_cents=fees, refund_cents=refunds,
                adjustment_cents=adjustments, net_cents=net, difference_cents=difference,
                reconciliation_status="needs_review" if difference or issues else "reconciled",
                purchase_ids=sorted(matches.values()), unmatched_transaction_ids=sorted(set(issues)),
                balance_transaction_ids=[r["id"] for r in rows], transactions=rows,
                recorded_at=datetime.now(timezone.utc).isoformat())


def reconcile_payout(store, provider, payout):
    scope = (provider.merchant_environment, provider.merchant_account_id)
    key = (*scope, payout["payout_id"])
    with store.connection() as db:
        _arrangement(db, scope, payout)
    # Fetch all pages before taking the write lock. Never persist partial results.
    rows = provider.payout_transactions(payout) if payout["payout_status"] == "paid" else None
    with store.connection() as db:
        db.execute("BEGIN IMMEDIATE")
        _arrangement(db, scope, payout)
        db.execute("""CREATE TABLE IF NOT EXISTS merchant_payouts (
            environment TEXT NOT NULL, merchant TEXT NOT NULL, payout_id TEXT NOT NULL,
            document TEXT NOT NULL, PRIMARY KEY(environment, merchant, payout_id))""")
        prior = db.execute("""SELECT document FROM merchant_payouts
                              WHERE environment=? AND merchant=? AND payout_id=?""", key).fetchone()
        history = []
        if prior:
            saved = json.loads(prior[0])
            if any(saved[k] != payout[k] for k in ("destination_id", "currency", "payout_cents")):
                raise ValueError("Conflicting payout identity")
            history = saved.pop("prior_evidence", [])
            for record in [saved, *history]:
                if record["event_id"] == payout["event_id"]:
                    if any(record.get(k) != v for k, v in payout.items()):
                        raise ValueError("Conflicting payout event")
                    return saved["reconciliation_status"]
            # A failure can follow a paid notification. Stale updates cannot
            # reopen a completed transfer or replace a recorded failure.
            if saved["payout_status"] == "failed":
                return saved["reconciliation_status"]
            if saved["payout_status"] == "paid":
                if rows is not None and saved["transactions"] != rows:
                    raise ValueError("Conflicting payout transactions")
                if payout["payout_status"] != "failed":
                    return saved["reconciliation_status"]
            if ("arrival_date" in payout and "arrival_date" in saved
                    and payout["arrival_date"] <= saved["arrival_date"]):
                return saved["reconciliation_status"]
            history.append(saved)

        if rows is None:
            evidence = dict(**payout, reconciliation_status="needs_review",
                            recorded_at=datetime.now(timezone.utc).isoformat())
        else:
            evidence = _summarize(db, payout, rows)
        if history:
            evidence["prior_evidence"] = history
        db.execute("""INSERT INTO merchant_payouts VALUES (?,?,?,?)
                      ON CONFLICT(environment, merchant, payout_id)
                      DO UPDATE SET document=excluded.document""", (*key, json.dumps(evidence)))
        return evidence["reconciliation_status"]


def recover_payout_provenance(*, store, graph, merchant_environment, merchant_account_id,
                              operator_id, authorize):
    """Replay committed merchant payouts independently of customer credit history."""
    scope = (merchant_environment, merchant_account_id)
    if (not all(isinstance(v, str) and v.strip() for v in (operator_id, *scope))
            or not callable(authorize) or authorize(operator_id, *scope) is not True):
        raise PermissionError("Payout recovery access denied")

    with closing(sqlite3.connect(store.path.as_uri() + "?mode=ro", uri=True)) as db:
        # The first payout creates this table.
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='merchant_payouts'").fetchone():
            return
        payouts = db.execute("""
            SELECT payout_id, document FROM merchant_payouts
            WHERE environment=? AND merchant=?
              AND (json_extract(document, '$.payout_status')='failed'
                   OR (json_extract(document, '$.payout_status')='paid'
                       AND json_extract(document, '$.reconciliation_status')='reconciled'))
            ORDER BY payout_id
        """, scope).fetchall()

    for payout_id, document in payouts:
        key = (*scope, payout_id)
        evidence = json.loads(document)
        if evidence["payout_status"] == "failed":
            _project_failed_payout(graph, key, evidence)
        else:
            _project_paid_evidence(graph, key, evidence)


def _project_failed_payout(graph, key, evidence):
    """Rebuild historical proofs from SQLite even when the destination is empty."""
    event_id = evidence.get("event_id")
    if ((evidence.get("merchant_environment"), evidence.get("merchant_account_id"),
         evidence.get("payout_id")) != key
            or not all(isinstance(v, str) and v.strip() for v in (*key, event_id))):
        raise ValueError("Invalid payout failure identity")

    for prior in evidence.get("prior_evidence", []):
        if prior.get("payout_status") == "paid" and prior.get("reconciliation_status") == "reconciled":
            _project_paid_evidence(graph, key, prior, historical=True)

    deposit = _financial_resource("payout", *key)
    failure = _financial_resource("payout-failure", *key, event_id)
    graph.add((deposit, RDF.type, _FIN.MerchantPayout))
    graph.add((deposit, _FIN.payoutId, Literal(key[2])))
    graph.add((failure, RDF.type, _FIN.PayoutFailure))
    graph.add((failure, _FIN.providerEventId, Literal(event_id)))
    if evidence.get("failure_code"):
        graph.add((failure, _FIN.failureCode, Literal(evidence["failure_code"])))
    graph.remove((deposit, _FIN.reconciliation, None))
    graph.set((deposit, _FIN.currentFailure, failure))


def project_reconciled_payout(*, store, graph, merchant_environment, merchant_account_id, payout_id):
    """Project committed settlement evidence without contacting the provider."""
    scope = (merchant_environment, merchant_account_id)
    key = (*scope, payout_id)
    with closing(sqlite3.connect(store.path.as_uri() + "?mode=ro", uri=True)) as db:
        row = db.execute("""
            SELECT document FROM merchant_payouts
            WHERE environment=? AND merchant=? AND payout_id=?
        """, key).fetchone()
    if row is None:
        raise ValueError("No committed payout for this merchant")
    _project_paid_evidence(graph, key, json.loads(row[0]))


def _project_paid_evidence(graph, key, evidence, *, historical=False):
    scope = key[:2]
    payout_id = key[2]
    if ((evidence.get("merchant_environment"), evidence.get("merchant_account_id"),
         evidence.get("payout_id")) != key
            or evidence.get("payout_status") != "paid"
            or evidence.get("reconciliation_status") != "reconciled"
            or evidence.get("difference_cents") != 0
            or evidence.get("unmatched_transaction_ids")):
        raise ValueError("Payout lacks matching reconciled evidence")

    purchases = evidence.get("purchase_ids")
    event_id = evidence.get("event_id")
    currency = evidence.get("currency")
    if not isinstance(purchases, list) or any(
        not isinstance(value, str) or not value.strip()
        for value in (*key, event_id, currency, *purchases)
    ):
        raise ValueError("Invalid payout identifiers or currency")
    amounts = {
        _FIN.grossCents: evidence.get("gross_cents"),
        _FIN.feeCents: evidence.get("fee_cents"),
        _FIN.refundCents: evidence.get("refund_cents"),
        _FIN.adjustmentCents: evidence.get("adjustment_cents"),
        _FIN.netCents: evidence.get("net_cents"),
    }
    paid = evidence.get("payout_cents")
    if (any(type(value) is not int for value in (paid, *amounts.values()))
            or paid != amounts[_FIN.netCents]
            or paid != amounts[_FIN.grossCents] - amounts[_FIN.feeCents]
                       - amounts[_FIN.refundCents] + amounts[_FIN.adjustmentCents]):
        raise ValueError("Inconsistent payout totals")

    deposit = _financial_resource("payout", *key)
    proof = _financial_resource("reconciliation", *key, event_id)
    graph.add((deposit, RDF.type, _FIN.MerchantPayout))
    graph.add((deposit, _FIN.payoutId, Literal(payout_id)))
    graph.add((deposit, _FIN.currency, Literal(currency)))
    graph.add((deposit, _FIN.amountCents, Literal(paid)))
    link = _FIN.priorReconciliation if historical else _FIN.reconciliation
    graph.add((deposit, link, proof))
    graph.add((proof, RDF.type, _FIN.PayoutReconciliation))
    graph.add((proof, _FIN.providerEventId, Literal(event_id)))
    for predicate, cents in amounts.items():
        graph.add((proof, predicate, Literal(cents)))
    # Purchases contribute to the aggregate through the reconciliation only.
    for purchase_id in purchases:
        purchase = _financial_resource("purchase", *scope, purchase_id)
        graph.add((proof, _FIN.purchase, purchase))
        graph.add((purchase, RDF.type, _FIN.CreditPurchase))
        graph.add((purchase, _FIN.purchaseId, Literal(purchase_id)))


def _verification_credit(db, tables, purchase):
    """Verify original issuance, independent of subsequent credit use."""
    if not {"payment_credit_issuances", "cv_credit_lots", "cv_credit_history"} <= tables:
        return None
    quantity = purchase["accepted_quote"]["quantity"]
    if type(quantity) is not int or quantity <= 0:
        return None
    rows = db.execute("""
        SELECT h.event_id
        FROM payment_credit_issuances i
        JOIN cv_credit_lots l ON l.lot_id=i.lot_id AND l.payment_id=i.payment_id
        JOIN cv_credit_history h ON json_extract(h.document,'$.lot_id')=i.lot_id
        WHERE i.merchant_environment='production' AND i.purchase_id=? AND i.payment_id=?
          AND l.account_id=? AND json_extract(h.document,'$.customer_account_id')=l.account_id
          AND json_extract(h.document,'$.merchant_environment')=i.merchant_environment
          AND json_extract(h.document,'$.kind')='purchased_credits_issued'
          AND json_extract(h.document,'$.payment_id')=i.payment_id
          AND json_extract(h.document,'$.purchase_id')=i.purchase_id
          AND json_extract(h.document,'$.quantity')=?
    """, (purchase["purchase_id"], purchase["payment_id"],
          purchase["customer_account_id"], quantity)).fetchall()
    return rows[0][0] if len(rows) == 1 else None


def _live_refund_stage(db, tables, approval, purchase):
    """Only the approved request on the original production payment can count."""
    key = approval.get("refund_request_key")
    account = purchase.get("customer_account_id")
    if ("credit_refunds" not in tables or not account or not purchase.get("payment_id")
            or not isinstance(key, str) or not key.strip()):
        return "pending"
    row = db.execute(
        "SELECT document FROM credit_refunds WHERE account_id=? AND request_key=?",
        (account, key),
    ).fetchone()
    refund = json.loads(row[0]) if row else {}
    expected = dict(merchant_environment="production", merchant_account_id=approval["merchant_account_id"],
                    customer_account_id=account, purchase_id=approval["purchase_id"],
                    payment_id=purchase["payment_id"], idempotency_key=key)
    if not isinstance(refund, dict) or not expected.items() <= refund.items():
        return "pending"
    if refund.get("status") == "failed":
        return "failed"
    if refund.get("status") == "completed" and all(
        isinstance(refund.get(field), str) and refund[field].strip()
        for field in ("refund_id", "provider_event_id", "completed_at")
    ):
        return "completed"
    return "pending"


def record_production_verification(store, *, procedure_id):
    """Report an operator-approved procedure from committed records only.

    Approval is supplied independently. This function neither grants approval
    nor contacts the provider, creates a charge, issues credits or moves money.
    """
    with store.connection() as db:
        db.execute("BEGIN IMMEDIATE")
        tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if "production_verification_approvals" not in tables:
            raise PermissionError("Production verification requires prior approval")
        row = db.execute("SELECT document FROM production_verification_approvals WHERE procedure_id=?",
                         (procedure_id,)).fetchone()
        approval = json.loads(row[0]) if row else {}
        required = ("procedure_id", "approved_by", "merchant_account_id", "purchase_id", "payout_id")
        if (not isinstance(approval, dict) or approval.get("status") != "approved"
                or approval.get("procedure_id") != procedure_id
                or approval.get("merchant_environment") != "production"
                or any(not isinstance(approval.get(k), str) or not approval[k].strip() for k in required)):
            raise PermissionError("No matching production verification approval")

        merchant = approval["merchant_account_id"]
        order = approval["purchase_id"]
        scope = dict(merchant_environment="production", merchant_account_id=merchant)
        purchase = {}
        if "credit_purchases" in tables:
            row = db.execute("SELECT customer_account_id, document FROM credit_purchases WHERE purchase_id=?",
                             (order,)).fetchone()
            if row:
                purchase = json.loads(row[1])
                if (not scope.items() <= purchase.items() or purchase.get("purchase_id") != order
                        or purchase.get("customer_account_id") != row[0]):
                    raise PermissionError("Purchase outside approved scope")

        checkout = purchase.get("checkout_id")
        payment = purchase.get("payment_id")
        state = purchase.get("status", "unverified")
        captured = state == "paid" and bool(payment and purchase.get("confirmed_at"))
        issuance = _verification_credit(db, tables, purchase) if captured else None
        payout = {}
        if "merchant_payouts" in tables:
            row = db.execute("""
                SELECT document FROM merchant_payouts
                WHERE environment='production' AND merchant=? AND payout_id=?
            """, (merchant, approval["payout_id"])).fetchone()
            if row:
                payout = json.loads(row[0])
                if (not scope.items() <= payout.items()
                        or payout.get("payout_id") != approval["payout_id"]):
                    raise PermissionError("Payout outside approved scope")

        stages = {
            "checkout": "created" if checkout else "failed" if purchase.get("checkout_failure") else "unverified",
            "capture": "captured" if captured else "unverified" if state == "paid" else state,
            "credit": "issued" if issuance is not None else "not_issued",
            "payout": payout.get("payout_status", "unverified"),
        }
        linked = payout.get("purchase_ids", [])
        ready = bool(checkout and captured and issuance is not None
                     and stages["payout"] == "paid" and payout.get("reconciliation_status") == "reconciled"
                     and isinstance(linked, list) and linked.count(order) == 1
                     and payout.get("difference_cents", 0) == 0
                     and not payout.get("unmatched_transaction_ids"))
        report = dict(procedure_id=procedure_id, approved_by=approval["approved_by"],
                      environment="production", merchant_account_id=merchant, purchase_id=order,
                      checkout_id=checkout, payment_id=payment, issuance_event_id=issuance,
                      payout_id=payout.get("payout_id"), stages=stages, production_ready=ready,
                      reconciliation_status=payout.get("reconciliation_status", "unverified"))
        if approval.get("procedure_type") == "IT-98":
            stages["refund"] = _live_refund_stage(db, tables, approval, purchase)
            if stages["payout"] in ("unverified", "in_transit"):
                stages["payout"] = "pending"
            report["production_ready"] = ready and stages["refund"] == "completed"
            # Full LQAS sign-off remains manual, even with complete financial evidence.
            if "failed" in stages.values():
                report["result"] = "RED"
            elif not report["production_ready"]:
                report["result"] = "INCOMPLETE"
            else:
                report["result"] = "AWAITING_SIGN_OFF"

        db.execute("""CREATE TABLE IF NOT EXISTS production_verification_reports (
            report_id INTEGER PRIMARY KEY, procedure_id TEXT NOT NULL, document TEXT NOT NULL)""")
        previous = db.execute("""
            SELECT document FROM production_verification_reports
            WHERE procedure_id=? ORDER BY report_id DESC LIMIT 1
        """, (procedure_id,)).fetchone()
        if previous:
            saved = json.loads(previous[0])
            if all(saved.get(key) == value for key, value in report.items()):
                return saved
        report["recorded_at"] = datetime.now(timezone.utc).isoformat()
        db.execute("INSERT INTO production_verification_reports(procedure_id, document) VALUES (?, ?)",
                   (procedure_id, json.dumps(report)))
        return report
