"""Customer-account-owned validation credit services."""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing, nullcontext
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from typing import Iterable, Mapping, Protocol
from urllib.parse import quote
from uuid import uuid4

from rdflib import Graph, Literal, Namespace, RDF, URIRef

from rdflib.namespace import XSD

from app.adapters.customer_rdf_store import CommitOutcomeUnconfirmedError, PersistenceUnavailableError
from app.services.account_authorization import (
    AuthorizationResult,
    CustomerAccountActivity,
    authorize_customer_activity,
)
from app.services.customer_accounts import CustomerAccountMembership, CustomerAccountRole


@dataclass(frozen=True)
class ValidationCreditLot:
    """A quantity of validation credits owned by one customer account."""

    validation_credit_lot_id: str
    customer_account_id: str
    payment_id: str
    remaining_quantity: int


class CompletedPayment(Protocol):
    payment_id: str
    customer_account_id: str
    status: str


class ValidationCreditIdGenerator(Protocol):
    def new_validation_credit_lot_id(self) -> str: ...


class ValidationCreditRepository(Protocol):
    def add(self, credit_lot: ValidationCreditLot) -> None: ...

    def save(self, credit_lot: ValidationCreditLot) -> None: ...


class CreditHistory(Protocol):
    def record(self, **event: object) -> None: ...


def issue_validation_credits(
    payment: CompletedPayment,
    purchaser: CustomerAccountMembership,
    quantity: int,
    id_generator: ValidationCreditIdGenerator,
    credit_repository: ValidationCreditRepository,
    credit_history: CreditHistory,
) -> ValidationCreditLot:
    """Issue a completed purchase to its customer account."""

    if payment.status != "completed":
        raise ValueError("Validation credits require a completed payment.")
    if quantity <= 0:
        raise ValueError("Validation credit quantity must be positive.")

    authorization = authorize_customer_activity(
        purchaser,
        payment.customer_account_id,
        CustomerAccountActivity.PURCHASE_VALIDATION_CREDITS,
    )
    if authorization.result is AuthorizationResult.DENIED:
        raise PermissionError(
            "Billing authority is required in the payment's account."
        )

    credit_lot = ValidationCreditLot(
        validation_credit_lot_id=(
            id_generator.new_validation_credit_lot_id()
        ),
        customer_account_id=payment.customer_account_id,
        payment_id=payment.payment_id,
        remaining_quantity=quantity,
    )
    credit_repository.add(credit_lot)
    credit_history.record(
        event_type="validation_credits_issued",
        customer_account_id=credit_lot.customer_account_id,
        actor_id=purchaser.human_user_id,
        payment_id=payment.payment_id,
        validation_credit_lot_id=credit_lot.validation_credit_lot_id,
        quantity=quantity,
    )
    return credit_lot


def consume_validation_credit(
    credit_lot: ValidationCreditLot,
    actor_id: str,
    credit_repository: ValidationCreditRepository,
    credit_history: CreditHistory,
) -> ValidationCreditLot:
    """Consume one account-owned credit and attribute the acting identity."""

    if credit_lot.remaining_quantity <= 0:
        raise ValueError("The validation credit lot is exhausted.")

    updated_credit_lot = replace(
        credit_lot,
        remaining_quantity=credit_lot.remaining_quantity - 1,
    )
    credit_repository.save(updated_credit_lot)
    credit_history.record(
        event_type="validation_credit_consumed",
        customer_account_id=credit_lot.customer_account_id,
        actor_id=actor_id,
        validation_credit_lot_id=credit_lot.validation_credit_lot_id,
        quantity=1,
    )
    return updated_credit_lot


def refundable_value_cents(
    *,
    eligible_lots: Iterable[ValidationCreditLot],
    purchases_by_payment: Mapping[str, Mapping[str, object]],
) -> int:
    """Value pre-authorized unused credits against captured USD snapshots.

    The caller supplies eligible quantities and trusted purchase evidence.
    Never round a fractional cent without an allocation policy.
    """
    seen = set()
    quantities: dict[str, int] = {}
    account = None
    for lot in eligible_lots:
        if account is None:
            account = lot.customer_account_id
        if lot.customer_account_id != account:
            raise ValueError("Refund lots must belong to one account")
        if lot.validation_credit_lot_id in seen:
            raise ValueError("Duplicate refund lot")
        seen.add(lot.validation_credit_lot_id)
        units = lot.remaining_quantity
        if type(units) is not int or units < 0:
            raise ValueError("Invalid eligible credit quantity")
        payment = lot.payment_id
        if payment.startswith("signup:"):
            continue
        quantities[payment] = quantities.get(payment, 0) + units

    total = 0
    for payment, units in quantities.items():
        purchase = purchases_by_payment.get(payment)
        if not purchase or purchase.get("customer_account_id") != account:
            raise ValueError("Missing or mismatched originating purchase")
        if purchase.get("currency") != "USD":
            raise ValueError("Expected a USD purchase")
        issued = purchase.get("quantity")
        paid = purchase.get("price_cents")
        if type(issued) is not int or issued <= 0 or units > issued:
            raise ValueError("Invalid original or refundable quantity")
        if type(paid) is not int or paid < 0:
            raise ValueError("Invalid original package price")
        cents, remainder = divmod(paid * units, issued)
        if remainder:
            raise ValueError("Refund requires fractional-cent allocation")
        total += cents
    return total


def _is_individual_refund(db, account_id):
    # Account type survives persona changes and predates explicit assignments.
    for table in ("customer_signup_accounts", "customer_invitation_activations",
                  "customer_signup_grants"):
        if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
                      (table,)).fetchone() and db.execute(
            f"SELECT 1 FROM {table} WHERE customer_account_id=? AND account_type='solo'",
            (account_id,),
        ).fetchone():
            return True
    return False


def request_credit_refund(
    *, store, customer_account_id: str, actor_id: str, purchase_id: str,
    lot_id: str, quantity: int, idempotency_key: str, provider,
) -> dict:
    """Queue individual requests for review. Reserve units only before dispatch."""
    if type(quantity) is not int or quantity <= 0 or not idempotency_key.strip():
        raise ValueError("A positive refund quantity and request key are required")
    request = dict(customer_account_id=customer_account_id, actor_id=actor_id,
                   purchase_id=purchase_id, lot_id=lot_id, quantity=quantity,
                   idempotency_key=idempotency_key)
    with store.connection() as db:
        # Serialize with validation's lot selection and debit.
        db.execute("BEGIN IMMEDIATE")
        authorized = db.execute("""
            SELECT 1 FROM entry_memberships m JOIN entry_accounts a USING(customer_account_id)
            WHERE m.customer_account_id=? AND m.user_account_id=? AND m.role=?
              AND m.active=1 AND a.active=1
        """, (customer_account_id, actor_id, CustomerAccountRole.BILLING_ADMINISTRATOR.value))
        if authorized.fetchone() is None:
            raise PermissionError("Active account billing authorization required")

        db.execute("""CREATE TABLE IF NOT EXISTS credit_refunds (
            account_id TEXT NOT NULL REFERENCES entry_accounts(customer_account_id),
            request_key TEXT NOT NULL,
            document TEXT NOT NULL,
            PRIMARY KEY(account_id, request_key))""")
        prior = db.execute(
            "SELECT document FROM credit_refunds WHERE account_id=? AND request_key=?",
            (customer_account_id, idempotency_key),
        ).fetchone()
        if prior:
            held = json.loads(prior[0])
            if not request.items() <= held.items():
                raise ValueError("Refund key already used for a different request")
            return held

        row = db.execute("""
            SELECT p.document, l.payment_id, l.remaining
            FROM credit_purchases p JOIN cv_credit_lots l ON l.account_id=p.customer_account_id
            WHERE p.customer_account_id=? AND p.purchase_id=? AND l.lot_id=?
        """, (customer_account_id, purchase_id, lot_id)).fetchone()
        if not row:
            raise ValueError("Insufficient eligible purchased credits")
        purchase = json.loads(row["document"])
        payment = row["payment_id"]
        if (not payment or payment.startswith("signup:") or purchase.get("status") != "paid"
                or purchase.get("payment_id") != payment
                or purchase.get("purchase_id") != purchase_id
                or purchase.get("customer_account_id") != customer_account_id):
            raise ValueError("Refund requires the original paid purchase")
        quote = purchase["accepted_quote"]
        issuance = db.execute("""
            SELECT event_id FROM cv_credit_history
            WHERE json_extract(document,'$.kind')='purchased_credits_issued'
              AND json_extract(document,'$.customer_account_id')=?
              AND json_extract(document,'$.lot_id')=?
              AND json_extract(document,'$.purchase_id')=?
              AND json_extract(document,'$.payment_id')=?
              AND json_extract(document,'$.quantity')=?
        """, (customer_account_id, lot_id, purchase_id, payment, quote["quantity"])).fetchone()
        if not issuance or row["remaining"] > quote["quantity"]:
            raise ValueError("Missing or inconsistent credit issuance")
        if row["remaining"] < quantity:
            raise ValueError(
                f"Requested {quantity} credits, but only {row['remaining']} are eligible "
                "for refund from this purchase. Only unused, available credits qualify. "
                "Consumed, previously refunded, and held credits are excluded."
            )
        amount = refundable_value_cents(
            eligible_lots=[ValidationCreditLot(lot_id, customer_account_id, payment, quantity)],
            purchases_by_payment={payment: {**quote, "customer_account_id": customer_account_id}},
        )
        if amount <= 0:
            raise ValueError("No captured value to refund")
        record = dict(**request, payment_id=payment, issuance_event_id=issuance[0],
                      amount_cents=amount, currency="USD")
        for field in ("merchant_account_id", "merchant_environment"):
            record[field] = purchase.get(field)
            if getattr(provider, field, record[field]) != record[field]:
                raise ValueError("Refund provider does not match originating merchant")
        timestamp = datetime.now(timezone.utc).isoformat()
        if _is_individual_refund(db, customer_account_id):
            # Review is not a reservation. Recheck eligibility before any future hold.
            pending = dict(**record, status="pending_review", requested_at=timestamp)
            db.execute("INSERT INTO credit_refunds(account_id, request_key, document) VALUES(?,?,?)",
                       (customer_account_id, idempotency_key, json.dumps(pending)))
            return pending

        held = dict(**record, status="held", held_at=timestamp)
        db.execute("UPDATE cv_credit_lots SET remaining=remaining-? WHERE lot_id=?",
                   (quantity, lot_id))
        db.execute("INSERT INTO credit_refunds(account_id, request_key, document) VALUES(?,?,?)",
                   (customer_account_id, idempotency_key, json.dumps(held)))
        db.execute("INSERT INTO cv_credit_history(document) VALUES(?)", (json.dumps({
            **held, "kind": "refund_credits_held", "effective_at": held["held_at"],
        }),))

    # The hold survives an ambiguous transport failure. Never dispatch a replay.
    result = provider.request_refund(payment_id=payment, amount_cents=amount, currency="USD",
                                     idempotency_key=idempotency_key)
    # Correlate a pending response without treating it as proof of settlement.
    refund_id = result.get("refund_id") if isinstance(result, dict) else None
    if isinstance(refund_id, str) and refund_id.strip():
        with store.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            held = read_refund(db, customer_account_id, idempotency_key)
            if held["status"] == "held":
                held["refund_id"] = refund_id
                _save_refund(db, held)
            elif held.get("refund_id") != refund_id:
                raise ValueError("Provider refund reference conflict")
    return held


def read_refund(db, account_id, key):
    if not db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='credit_refunds'"
    ).fetchone():
        return None
    row = db.execute(
        "SELECT document FROM credit_refunds WHERE account_id=? AND request_key=?",
        (account_id, key),
    ).fetchone()
    return json.loads(row[0]) if row else None


def _save_refund(db, refund):
    db.execute(
        "UPDATE credit_refunds SET document=? WHERE account_id=? AND request_key=?",
        (json.dumps(refund), refund["customer_account_id"], refund["idempotency_key"]),
    )


def complete_verified_refund(store, facts):
    """Settle an authenticated provider event against its committed hold."""
    if facts.get("event_type") != "refund.succeeded" or facts.get("status") != "succeeded":
        raise ValueError("Expected a verified refund success")
    _settle_refund(store, facts, "completed")


def reconcile_verified_refund(store, facts):
    """Only an explicit terminal failure with zero refunded cents can release a hold."""
    if facts.get("status") == "succeeded":
        complete_verified_refund(store, facts)
        return "completed"
    if (facts.get("event_type") == "refund.failed" and facts.get("status") == "failed"
            and facts.get("definitive") is True and type(facts.get("refunded_cents")) is int
            and facts["refunded_cents"] == 0):
        _settle_refund(store, facts, "failed")
        return "failed"
    return "unresolved"


def _settle_refund(store, facts, outcome):
    match = ("customer_account_id", "idempotency_key", "purchase_id", "payment_id",
             "currency", "merchant_account_id", "merchant_environment")
    if (type(facts.get("amount_cents")) is not int
            or any(not isinstance(facts.get(k), str) or not facts[k].strip()
                   for k in (*match, "event_id", "refund_id"))):
        raise ValueError("Invalid refund evidence")
    with store.connection() as db:
        db.execute("BEGIN IMMEDIATE")
        refund = read_refund(db, facts["customer_account_id"], facts["idempotency_key"])
        if (not refund or any(refund.get(k) != facts[k] for k in (*match, "amount_cents"))
                or refund.get("refund_id", facts["refund_id"]) != facts["refund_id"]):
            raise ValueError("Refund does not match original hold")
        if refund["status"] not in ("held", outcome):
            raise ValueError("Refund has a conflicting outcome")

        # Multiple deliveries can carry distinct event IDs for the same refund.
        db.execute("""CREATE TABLE IF NOT EXISTS credit_refund_events (
            environment TEXT NOT NULL, merchant TEXT NOT NULL, event_id TEXT NOT NULL,
            refund_id TEXT NOT NULL, account_id TEXT NOT NULL, request_key TEXT NOT NULL,
            PRIMARY KEY(environment, merchant, event_id))""")
        scope = (facts["merchant_environment"], facts["merchant_account_id"])
        identity = (facts["refund_id"], facts["customer_account_id"], facts["idempotency_key"])
        conflict = db.execute("""
            SELECT 1 FROM credit_refund_events WHERE environment=? AND merchant=?
              AND (event_id=? OR refund_id=?)
              AND (refund_id, account_id, request_key) != (?, ?, ?)
        """, (*scope, facts["event_id"], facts["refund_id"], *identity)).fetchone()
        if conflict:
            raise ValueError("Refund evidence already attributed elsewhere")
        db.execute("""INSERT INTO credit_refund_events VALUES (?, ?, ?, ?, ?, ?)
                      ON CONFLICT(environment, merchant, event_id) DO NOTHING""",
                   (*scope, facts["event_id"], *identity))
        if refund["status"] == outcome:
            return

        timestamp = datetime.now(timezone.utc).isoformat()
        refund.update(status=outcome, refund_id=facts["refund_id"],
                      provider_event_id=facts["event_id"])
        disputes = _matching_disputes(db, refund)
        if outcome == "failed":
            refund.update(failed_at=timestamp, released_at=timestamp,
                          definitive=True, refunded_cents=0)
            kinds = ("refund_failed", "refund_hold_released")
            if disputes:
                # The refund reservation ends, but these units are still disputed.
                _transfer_refund_hold(db, refund, disputes[0], timestamp)
            else:
                changed = db.execute("""
                    UPDATE cv_credit_lots SET remaining=remaining+?
                    WHERE lot_id=? AND account_id=? AND payment_id=?
                """, (refund["quantity"], refund["lot_id"], refund["customer_account_id"],
                      refund["payment_id"]))
                if changed.rowcount != 1:
                    raise ValueError("Original refund lot unavailable")
        else:
            refund["completed_at"] = timestamp
            kinds = ("refund_completed",)
            for dispute in disputes:
                if dispute["status"] == "reversed":
                    _record_overlap(db, refund, dispute, timestamp)
        _save_refund(db, refund)
        for kind in kinds:
            event = {**refund, "kind": kind, "effective_at": timestamp}
            if kind == "refund_hold_released":
                event.update(
                    corrects_event_id=_original_refund_hold_id(db, refund),
                    requested_by=refund["actor_id"],
                    actor_id="system:refund-reconciliation",
                    reason="Provider confirmed definitive refund failure with zero cents refunded.",
                )
            db.execute("INSERT INTO cv_credit_history(document) VALUES(?)", (json.dumps(event),))


def _original_refund_hold_id(db, refund):
    """Recover the committed hold even if dispatch ended before a provider ID arrived."""
    rows = db.execute("""
        SELECT event_id, document FROM cv_credit_history
        WHERE json_extract(document, '$.kind')='refund_credits_held'
          AND json_extract(document, '$.customer_account_id')=?
          AND json_extract(document, '$.idempotency_key')=?
    """, (refund["customer_account_id"], refund["idempotency_key"])).fetchall()
    if len(rows) != 1:
        raise ValueError("Missing or ambiguous original refund hold")
    event_id, document = rows[0]
    hold = json.loads(document)
    fields = ("merchant_environment", "merchant_account_id", "purchase_id", "payment_id",
              "lot_id", "issuance_event_id", "quantity", "amount_cents", "currency")
    if any(hold.get(field) != refund[field] for field in fields):
        raise ValueError("Original refund hold does not match settlement")
    return event_id


def _disputed_consumption(db, account, lot_id):
    """Match one-credit debits to later restorations in the same cycle."""
    debits = {}
    for event_id, kind, cycle in db.execute("""
        SELECT event_id, json_extract(document, '$.event_type'),
               json_extract(document, '$.validation_cycle_id')
        FROM cv_credit_history
        WHERE json_extract(document, '$.customer_account_id')=?
          AND json_extract(document, '$.validation_credit_lot_id')=?
          AND json_extract(document, '$.event_type') IN
              ('validation_credit_consumed', 'validation_credit_restored')
        ORDER BY event_id
    """, (account, lot_id)):
        if kind == "validation_credit_consumed":
            debits[event_id] = cycle
        elif cycle is not None:
            match = next((key for key in reversed(debits) if debits[key] == cycle), None)
            if match is not None:
                del debits[match]
    return list(debits)


def apply_verified_dispute(store, facts):
    """Apply a verified full-payment dispute opening or resolution atomically."""
    fields = ("merchant_environment", "merchant_account_id", "customer_account_id",
              "purchase_id", "payment_id", "currency", "dispute_id", "event_id")
    resolving = facts.get("event_type") == "dispute.resolved"
    opening = facts.get("event_type") == "dispute.opened"
    if (not (opening or resolving)
            or (opening and facts.get("status") != "open")
            or (resolving and facts.get("status") not in ("retained", "reversed"))
            or any(not isinstance(facts.get(k), str) or not facts[k].strip() for k in fields)
            or type(facts.get("amount_cents")) is not int or facts["amount_cents"] <= 0):
        raise ValueError("Invalid dispute evidence")
    scope = (facts["merchant_environment"], facts["merchant_account_id"])
    account, purchase_id, payment = (facts["customer_account_id"], facts["purchase_id"],
                                     facts["payment_id"])
    with store.connection() as db:
        # Share the validation/refund write lock from eligibility through reservation.
        db.execute("BEGIN IMMEDIATE")
        row = db.execute(
            "SELECT document FROM credit_purchases WHERE purchase_id=? AND customer_account_id=?",
            (purchase_id, account),
        ).fetchone()
        purchase = json.loads(row[0]) if row else {}
        quote = purchase.get("accepted_quote") or {}
        if (purchase.get("status") != "paid"
                or any(purchase.get(k) != facts[k] for k in fields[:5])
                or quote.get("currency") != facts["currency"]
                or quote.get("price_cents") != facts["amount_cents"]
                or type(quote.get("quantity")) is not int or quote["quantity"] <= 0):
            raise ValueError("Dispute does not match a full captured purchase")

        db.execute("""CREATE TABLE IF NOT EXISTS credit_disputes (
            environment TEXT NOT NULL, merchant TEXT NOT NULL, dispute_id TEXT NOT NULL,
            document TEXT NOT NULL, PRIMARY KEY(environment, merchant, dispute_id))""")
        db.execute("""CREATE TABLE IF NOT EXISTS credit_dispute_events (
            environment TEXT NOT NULL, merchant TEXT NOT NULL, event_id TEXT NOT NULL,
            dispute_id TEXT NOT NULL, PRIMARY KEY(environment, merchant, event_id))""")
        event_key = (*scope, facts["event_id"])
        event = db.execute("""
            SELECT dispute_id FROM credit_dispute_events
            WHERE environment=? AND merchant=? AND event_id=?
        """, event_key).fetchone()
        if event and event[0] != facts["dispute_id"]:
            raise ValueError("Dispute event already attributed elsewhere")
        db.execute("""INSERT INTO credit_dispute_events VALUES (?, ?, ?, ?)
                      ON CONFLICT(environment, merchant, event_id) DO NOTHING""",
                   (*event_key, facts["dispute_id"]))
        key = (*scope, facts["dispute_id"])
        prior = db.execute("""
            SELECT document FROM credit_disputes
            WHERE environment=? AND merchant=? AND dispute_id=?
        """, key).fetchone()
        evidence = {k: facts[k] for k in (*fields[:-1], "amount_cents")}
        if prior:
            dispute = json.loads(prior[0])
            if not evidence.items() <= dispute.items():
                raise ValueError("Conflicting dispute identity")
            if resolving:
                if dispute["status"] == facts["status"]:
                    return dispute["status"]
                if dispute["status"] != "open" or event:
                    raise ValueError("Conflicting dispute resolution or reused event")
                _resolve_dispute(db, key, dispute, facts, quote["quantity"])
            return dispute["status"]

        if resolving:
            raise ValueError("No matching dispute hold")
        issued = db.execute("""
            SELECT h.event_id, l.lot_id, l.remaining
            FROM cv_credit_history h JOIN cv_credit_lots l
              ON l.lot_id=json_extract(h.document,'$.lot_id')
            WHERE l.account_id=? AND l.payment_id=?
              AND json_extract(h.document,'$.kind')='purchased_credits_issued'
              AND json_extract(h.document,'$.customer_account_id')=l.account_id
              AND json_extract(h.document,'$.payment_id')=l.payment_id
              AND json_extract(h.document,'$.purchase_id')=?
              AND json_extract(h.document,'$.merchant_environment')=?
              AND json_extract(h.document,'$.quantity')=?
        """, (account, payment, purchase_id, scope[0], quote["quantity"])).fetchall()
        if len(issued) != 1 or not 0 <= issued[0]["remaining"] <= quote["quantity"]:
            raise ValueError("Missing or ambiguous disputed issuance")
        issuance_id, lot_id, available = issued[0]
        opened = datetime.now(timezone.utc).isoformat()
        dispute = dict(**evidence, status="open", provider_event_id=facts["event_id"],
                       lot_id=lot_id, issuance_event_id=issuance_id,
                       quantity=available, opened_at=opened)
        debits = _disputed_consumption(db, account, lot_id)
        if debits:
            cents, remainder = divmod(quote["price_cents"] * len(debits), quote["quantity"])
            if remainder:
                raise ValueError("Disputed value requires fractional-cent allocation")
            dispute["financial_review"] = {
                "status": "required",
                "consumed_quantity": len(debits),
                "amount_cents": cents,
                "consumption_event_ids": debits,
            }
        db.execute("UPDATE cv_credit_lots SET remaining=0 WHERE lot_id=?", (lot_id,))
        db.execute("INSERT INTO credit_disputes VALUES (?, ?, ?, ?)",
                   (*key, json.dumps(dispute)))
        db.execute("INSERT INTO cv_credit_history(document) VALUES (?)", (json.dumps({
            **dispute, "kind": "dispute_credits_held", "effective_at": opened,
        }),))
        return dispute["status"]


def _resolve_dispute(db, key, dispute, facts, issued):
    """Only retained payments return the original held units to availability."""
    held = dispute["quantity"]
    if type(held) is not int or not 0 <= held <= issued:
        raise ValueError("Invalid dispute hold")
    retained = facts["status"] == "retained"
    if retained:
        updated = db.execute("""
            UPDATE cv_credit_lots SET remaining=remaining+?
            WHERE lot_id=? AND account_id=? AND payment_id=?
              AND remaining BETWEEN 0 AND ?
        """, (held, dispute["lot_id"], dispute["customer_account_id"],
              dispute["payment_id"], issued - held))
        if updated.rowcount != 1:
            raise ValueError("Cannot release disputed credits")

    resolved = datetime.now(timezone.utc).isoformat()
    dispute.update(status=facts["status"], resolved_at=resolved,
                   resolution_event_id=facts["event_id"])
    db.execute("""
        UPDATE credit_disputes SET document=?
        WHERE environment=? AND merchant=? AND dispute_id=?
    """, (json.dumps(dispute), *key))
    db.execute("INSERT INTO cv_credit_history(document) VALUES (?)", (json.dumps({
        **dispute, "effective_at": resolved,
        "kind": "dispute_credits_released" if retained else "dispute_credits_removed",
    }),))
    if not retained:
        # Whichever terminal event commits second records the overlap.
        for refund in _matching_records(db, "credit_refunds", dispute):
            if refund["status"] == "completed":
                _record_overlap(db, refund, dispute, resolved)


def _matching_records(db, table, subject):
    # Both tables are created lazily. Scope by merchant and original issuance.
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
                      (table,)).fetchone():
        return
    query = {
        "credit_refunds": "SELECT document FROM credit_refunds WHERE account_id=?",
        "credit_disputes": """SELECT document FROM credit_disputes
                              WHERE json_extract(document,'$.customer_account_id')=?""",
    }[table]
    fields = ("merchant_environment", "merchant_account_id", "payment_id",
              "purchase_id", "lot_id", "issuance_event_id")
    for doc, in db.execute(query, (subject["customer_account_id"],)):
        record = json.loads(doc)
        if all(record[field] == subject[field] for field in fields):
            yield record


def _matching_disputes(db, refund):
    matches = [d for d in _matching_records(db, "credit_disputes", refund)
               if d["status"] in ("open", "reversed")]
    # A final reversal takes precedence over any subsequent open claim.
    return sorted(matches, key=lambda d: d["status"] != "reversed")


def _transfer_refund_hold(db, refund, dispute, timestamp):
    # These credits were excluded from the original dispute hold.
    if dispute["status"] == "open":
        dispute["quantity"] += refund["quantity"]
        db.execute("""
            UPDATE credit_disputes SET document=?
            WHERE environment=? AND merchant=? AND dispute_id=?
        """, (json.dumps(dispute), dispute["merchant_environment"],
              dispute["merchant_account_id"], dispute["dispute_id"]))
        kind = "dispute_credits_held"
    else:
        kind = "dispute_credits_removed"
    db.execute("INSERT INTO cv_credit_history(document) VALUES (?)", (json.dumps({
        **refund, "dispute_id": dispute["dispute_id"], "kind": kind,
        "effective_at": timestamp, "status": dispute["status"],
    }),))


def _record_overlap(db, refund, dispute, timestamp):
    db.execute("INSERT INTO cv_credit_history(document) VALUES (?)", (json.dumps({
        **refund, "kind": "reconciliation_required", "status": "unresolved",
        "reason": "refund_and_payment_reversal", "effective_at": timestamp,
        "dispute_id": dispute["dispute_id"],
        "resolution_event_id": dispute["resolution_event_id"],
    }),))


def _financial_resource(kind, *parts):
    path = "/".join(quote(str(value), safe="") for value in parts)
    return URIRef(f"https://dynamicontology.com/uad36/financial/{kind}/{path}")

_FIN = Namespace("https://dynamicontology.com/uad36/financial#")


def _projection_db(store, db=None):
    """Reuse the reconciliation snapshot when projecting multiple events."""
    if db is not None:
        return nullcontext(db)
    return closing(sqlite3.connect(store.path.as_uri() + "?mode=ro", uri=True))


def project_purchased_credit_issuance(*, store, event_id: int, graph, _db=None):
    """Project one committed SQLite event into an authorized caller's RDF graph."""
    if type(event_id) is not int or event_id <= 0:
        raise ValueError("Expected a positive ledger event ID")
    # Use a single read-only snapshot. The normal store connection also initializes tables.
    with _projection_db(store, _db) as db:
        row = db.execute("""
            SELECT h.document, p.document, p.customer_account_id
            FROM cv_credit_history h
            JOIN payment_credit_issuances i
              ON i.purchase_id=json_extract(h.document,'$.purchase_id')
             AND i.payment_id=json_extract(h.document,'$.payment_id')
             AND i.merchant_environment=json_extract(h.document,'$.merchant_environment')
             AND i.lot_id=json_extract(h.document,'$.lot_id')
            JOIN credit_purchases p ON p.purchase_id=i.purchase_id
            JOIN cv_credit_lots l ON l.lot_id=i.lot_id AND l.payment_id=i.payment_id
             AND l.account_id=p.customer_account_id
            WHERE h.event_id=? AND json_extract(h.document,'$.kind')='purchased_credits_issued'
              AND json_extract(h.document,'$.customer_account_id')=p.customer_account_id
        """, (event_id,)).fetchone()
    if row is None:
        raise ValueError("No matching committed purchased-credit issuance")
    event, order, account_id = json.loads(row[0]), json.loads(row[1]), row[2]
    terms = order.get("accepted_quote") or {}
    links = ("purchase_id", "payment_id", "merchant_environment", "customer_account_id")
    identifiers = [event[k] for k in links] + [
        event["lot_id"], order.get("merchant_account_id"), order.get("quote_id")]
    if (any(not isinstance(v, str) or not v.strip() for v in identifiers)
            or order.get("status") != "paid" or any(order.get(k) != event[k] for k in links)
            or terms.get("status") != "accepted" or terms.get("quote_id") != order["quote_id"]
            or terms.get("customer_account_id") != account_id
            or not terms.get("catalog_version") or terms["catalog_version"] != event.get("catalog_version")
            or type(event.get("quantity")) is not int or event["quantity"] <= 0
            or type(terms.get("quantity")) is not int or terms["quantity"] != event["quantity"]
            or type(terms.get("price_cents")) is not int or terms["price_cents"] <= 0
            or terms.get("currency") != "USD"):
        raise ValueError("Inconsistent issuance or accepted purchase terms")

    fin = _FIN
    scope = (order["merchant_environment"], order["merchant_account_id"])
    issuance = _financial_resource("issuance", *scope, order["purchase_id"], event_id)
    purchase = _financial_resource("purchase", *scope, order["purchase_id"])
    account = _financial_resource("account", account_id)
    payment = _financial_resource("payment", *scope, order["payment_id"])
    accepted = _financial_resource("quote", account_id, order["quote_id"])
    # Explicit predicates only. Never serialize a purchase or provider document wholesale.
    for triple in (
        (issuance, RDF.type, fin.PurchasedCreditIssuance),
        (issuance, fin.ledgerEventId, Literal(event_id)),
        (issuance, fin.creditQuantity, Literal(event["quantity"])),
        (issuance, fin.lotId, Literal(event["lot_id"])),
        (issuance, fin.purchase, purchase),
        (purchase, RDF.type, fin.CreditPurchase),
        (purchase, fin.purchaseId, Literal(order["purchase_id"])),
        (purchase, fin.account, account),
        (purchase, fin.payment, payment),
        (purchase, fin.acceptedQuote, accepted),
        (account, RDF.type, fin.CustomerAccount),
        (account, fin.accountId, Literal(account_id)),
        (accepted, RDF.type, fin.AcceptedQuote),
        (accepted, fin.quoteId, Literal(order["quote_id"])),
        (accepted, fin.catalogVersion, Literal(terms["catalog_version"])),
        (payment, RDF.type, fin.ProviderPayment),
        (payment, fin.paymentId, Literal(order["payment_id"])),
        (payment, fin.merchantEnvironment, Literal(scope[0])),
        (payment, fin.merchantAccountId, Literal(scope[1])),
        (payment, fin.amountCents, Literal(terms["price_cents"])),
        (payment, fin.currency, Literal(terms["currency"])),
    ):
        graph.add(triple)


class _GrantEvidenceConflict(ValueError):
    """A ledger grant cannot be verified against its onboarding records."""


def project_complimentary_grant(*, store, event_id: int, graph, _db=None):
    """Derive grant provenance from one committed onboarding event, independent of balance."""
    if type(event_id) is not int or event_id <= 0:
        raise ValueError("Expected a positive ledger event ID")
    # The legacy payment_id on a signup lot holds its onboarding reference.
    with _projection_db(store, _db) as db:
        if not db.in_transaction:
            db.execute("BEGIN")
        source = db.execute(
            "SELECT json_extract(document,'$.source') FROM cv_credit_history WHERE event_id=?",
            (event_id,),
        ).fetchone()
        invitation = source is not None and source[0] == "invitation"
        if invitation:
            row = db.execute("""
                SELECT a.lot_id, a.customer_account_id, a.granted_credits, NULL, l.payment_id
                FROM cv_credit_history h
                JOIN customer_invitation_activations a
                  ON a.invitation_id=json_extract(h.document,'$.invitation_id')
                 AND a.customer_account_id=json_extract(h.document,'$.customer_account_id')
                 AND a.lot_id=json_extract(h.document,'$.lot_id')
                 AND a.granted_credits=json_extract(h.document,'$.quantity')
                JOIN customer_invitations i ON i.invitation_id=a.invitation_id
                 AND i.status='activated' AND i.offered_credits=a.granted_credits
                JOIN cv_credit_lots l ON l.lot_id=a.lot_id AND l.account_id=a.customer_account_id
                 AND l.payment_id=('invitation:' || a.invitation_id)
                WHERE h.event_id=? AND json_extract(h.document,'$.kind')='introductory_credits_granted'
                  AND json_type(h.document,'$.quantity')='integer' AND a.granted_credits>0
            """, (event_id,)).fetchone()
        else:
            row = db.execute("""
                SELECT g.lot_id, g.customer_account_id, g.granted_credits, a.offer_version,
                       l.payment_id
                FROM cv_credit_history h
                JOIN customer_signup_grants g
                  ON g.lot_id=json_extract(h.document,'$.lot_id')
                 AND g.customer_account_id=json_extract(h.document,'$.customer_account_id')
                 AND g.granted_credits=json_extract(h.document,'$.quantity')
                JOIN cv_credit_lots l ON l.lot_id=g.lot_id AND l.account_id=g.customer_account_id
                 AND l.payment_id=('signup:' || g.user_account_id)
                LEFT JOIN appraiser_license_grants a ON a.lot_id=g.lot_id
                WHERE h.event_id=? AND json_extract(h.document,'$.kind')='introductory_credits_granted'
                  AND json_extract(h.document,'$.source')='signup'
                  AND json_type(h.document,'$.quantity')='integer'
                  AND g.granted_credits>0
                  AND (
                    (a.lot_id IS NOT NULL
                     AND a.offer_version=json_extract(h.document,'$.offer_version')
                     AND a.license_number=json_extract(h.document,'$.license_number')
                     AND a.issuing_state=json_extract(h.document,'$.issuing_state')
                     AND l.payment_id=json_extract(h.document,'$.onboarding_event'))
                    OR
                    -- Historical signup lots carry their own onboarding reference.
                    -- Partial license evidence must never qualify as a legacy grant.
                    (a.lot_id IS NULL
                     AND json_type(h.document,'$.offer_version') IS NULL
                     AND json_type(h.document,'$.license_number') IS NULL
                     AND json_type(h.document,'$.issuing_state') IS NULL
                     AND json_type(h.document,'$.expires_at') IS NULL
                     AND json_extract(h.document,'$.invitation_id') IS NULL
                     AND (json_type(h.document,'$.onboarding_event') IS NULL
                          OR l.payment_id=json_extract(h.document,'$.onboarding_event')))
                  )
            """, (event_id,)).fetchone()
    if row is None:
        raise _GrantEvidenceConflict("No matching committed complimentary grant")
    lot_id, account_id, quantity, version, onboarding_id = row
    if any(not isinstance(v, str) or not v.strip() for v in (lot_id, account_id, onboarding_id)):
        raise _GrantEvidenceConflict("Missing complimentary grant identifiers")
    if version is not None and (not isinstance(version, str) or not version.strip()):
        raise _GrantEvidenceConflict("Missing complimentary grant identifiers")

    fin = _FIN
    grant = _financial_resource("grant", lot_id, event_id)
    account = _financial_resource("account", account_id)
    onboarding = _financial_resource("onboarding", onboarding_id)
    for triple in (
        (grant, RDF.type, fin.ComplimentaryGrant),
        (grant, fin.ledgerEventId, Literal(event_id)),
        (grant, fin.lotId, Literal(lot_id)),
        (grant, fin.creditQuantity, Literal(quantity)),
        (grant, fin.account, account),
        (grant, fin.onboardingEvent, onboarding),
        (account, RDF.type, fin.CustomerAccount),
        (account, fin.accountId, Literal(account_id)),
        (onboarding, RDF.type, fin.OnboardingEvent),
        (onboarding, fin.onboardingEventId, Literal(onboarding_id)),
    ):
        graph.add(triple)
    if invitation:
        graph.add((onboarding, RDF.type, fin.InvitationActivation))
    elif version is not None:
        offer = _financial_resource("offer", version)
        graph.add((grant, fin.offer, offer))
        graph.add((offer, RDF.type, fin.IntroductoryOffer))
        graph.add((offer, fin.offerVersion, Literal(version)))


# Operation field, available-credit multiplier, and predecessor kind.
_CHANGE_RULES = {
    "validation_credit_consumed": ("validation_cycle_id", -1, None),
    "validation_credit_restored": ("validation_cycle_id", 1, "validation_credit_consumed"),
    "credit_adjustment": ("adjustment_id", 1, None),
    "refund_credits_held": ("idempotency_key", -1, None),
    "refund_completed": ("idempotency_key", 0, "refund_credits_held"),
    "refund_failed": ("idempotency_key", 0, "refund_credits_held"),
    "refund_hold_released": ("idempotency_key", 1, "refund_credits_held"),
    "dispute_credits_held": ("dispute_id", -1, None),
    "dispute_credits_released": ("dispute_id", 1, "dispute_credits_held"),
    "dispute_credits_removed": ("dispute_id", 0, "dispute_credits_held"),
}


def _change_origin(db, prior, event, lot_id, account_id):
    origins = [(key, row) for key, row in prior.items()
               if row.get("kind") in ("purchased_credits_issued", "introductory_credits_granted")]
    if len(origins) != 1:
        raise ValueError("Missing or ambiguous credit origin")
    key, issued = origins[0]
    if event.get("issuance_event_id", key) != key:
        raise ValueError("Credit origin does not match the ledger")
    if issued["kind"] == "introductory_credits_granted":
        return _financial_resource("grant", lot_id, key)
    purchase = issued["purchase_id"]
    row = db.execute("""
        SELECT json_extract(document, '$.merchant_account_id')
        FROM credit_purchases WHERE purchase_id=? AND customer_account_id=?
    """, (purchase, account_id)).fetchone()
    if not row or not row[0] or any(
        event.get(field, issued[field]) != issued[field]
        for field in ("purchase_id", "payment_id", "merchant_environment")
    ) or event.get("merchant_account_id", row[0]) != row[0]:
        raise ValueError("Credit change does not match the originating purchase")
    return _financial_resource("issuance", issued["merchant_environment"], row[0], purchase, key)


def project_credit_change(*, store, event_id: int, graph, _db=None):
    """Append one committed change, using only the history of its own account and lot."""
    if type(event_id) is not int or event_id <= 0:
        raise ValueError("Expected a positive ledger event ID")
    with _projection_db(store, _db) as db:
        if not db.in_transaction:
            db.execute("BEGIN")
        row = db.execute("""
            SELECT h.document, l.account_id, l.lot_id FROM cv_credit_history h
            JOIN cv_credit_lots l ON l.account_id=json_extract(h.document,'$.customer_account_id')
             AND l.lot_id=coalesce(json_extract(h.document,'$.lot_id'),
                                   json_extract(h.document,'$.validation_credit_lot_id'))
            WHERE h.event_id=?
        """, (event_id,)).fetchone()
        if not row:
            raise ValueError("No matching committed credit change")
        document, account_id, lot_id = row
        event = json.loads(document)
        kind = event.get("kind") or event.get("event_type")
        if kind not in _CHANGE_RULES:
            raise ValueError("Unsupported credit change")
        field, factor, predecessor = _CHANGE_RULES[kind]
        operation = event.get(field)
        quantity = event.get("quantity")
        if not isinstance(operation, str) or not operation.strip() or type(quantity) is not int:
            raise ValueError("Missing credit operation or invalid quantity")
        if quantity < 0 and kind != "credit_adjustment":
            raise ValueError("Invalid credit change quantity")
        prior = {key: json.loads(doc) for key, doc in db.execute("""
            SELECT event_id, document FROM cv_credit_history
            WHERE event_id < ? AND json_extract(document,'$.customer_account_id')=?
              AND coalesce(json_extract(document,'$.lot_id'),
                           json_extract(document,'$.validation_credit_lot_id'))=?
        """, (event_id, account_id, lot_id))}
        origin = _change_origin(db, prior, event, lot_id, account_id)

    # A late refund release after reversal is removed separately from the original hold.
    if kind == "dispute_credits_removed" and event.get("refund_id"):
        factor = -1
    originals = set()
    if predecessor:
        originals = {key for key, old in prior.items()
                     if (old.get("kind") or old.get("event_type")) == predecessor
                     and old.get(field) == operation}
        if not originals:
            raise ValueError("Missing original operation")
    if "corrects_event_id" in event:
        key = event["corrects_event_id"]
        if (type(key) is not int or key not in prior or (originals and key not in originals)
                or (prior[key].get("kind") or prior[key].get("event_type")) not in _CHANGE_RULES):
            raise ValueError("Invalid correction reference")
        originals = {key}

    node = _financial_resource("change", account_id, lot_id, event_id)
    for predicate, value in (
        (RDF.type, _FIN.CreditChange),
        (_FIN.ledgerEventId, Literal(event_id)),
        (_FIN.account, _financial_resource("account", account_id)),
        (_FIN.creditOrigin, origin),
        (_FIN.operationId, Literal(operation)),
        (_FIN.changeKind, Literal(kind)),
        (_FIN.creditQuantity, Literal(quantity)),
        (_FIN.availableDelta, Literal(quantity * factor)),
    ):
        graph.add((node, predicate, value))
    for key in originals:
        graph.add((node, _FIN.originalEvent, _financial_resource("change", account_id, lot_id, key)))


def _credit_projector(kind):
    if kind == "purchased_credits_issued":
        return project_purchased_credit_issuance
    if kind == "introductory_credits_granted":
        return project_complimentary_grant
    if kind in _CHANGE_RULES:
        return project_credit_change
    return None


def _committed_credit_projection(store, event_id):
    if type(event_id) is not int or event_id <= 0:
        raise ValueError("Expected a positive ledger event ID")
    with closing(sqlite3.connect(store.path.as_uri() + "?mode=ro", uri=True)) as db:
        row = db.execute(
            "SELECT document FROM cv_credit_history WHERE event_id=?", (event_id,)
        ).fetchone()
    if row is None:
        raise ValueError("No committed credit event")
    event = json.loads(row[0])
    kind = event.get("kind") or event.get("event_type")
    project = _credit_projector(kind)
    if project is None:
        raise ValueError("Unsupported credit provenance event")
    # Validate SQLite evidence before attempting any destination I/O.
    expected = Graph()
    project(store=store, event_id=event_id, graph=expected)
    return expected


def _credit_publication_status(expected, graph):
    def values(source, node, predicate):
        # GraphDB can return RDF 1.1 plain literals as explicit xsd:string.
        return {Literal(str(value)) if isinstance(value, Literal) and value.datatype == XSD.string
                else value for value in source.objects(node, predicate)}

    complete = bool(expected)
    for node, predicate in set(expected.subject_predicates()):
        required = values(expected, node, predicate)
        observed = values(graph, node, predicate)
        if observed - required:
            return "conflicting"
        if observed != required:
            complete = False
    return "synchronized" if complete else "pending"


def _acknowledge_credit_publication(store, destination, event_id):
    """Record verified delivery separately from the immutable financial ledger."""
    with closing(sqlite3.connect(store.path.as_uri() + "?mode=rw", uri=True)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        db.execute("""
            CREATE TABLE IF NOT EXISTS cv_credit_publication_receipts (
                repository_url TEXT NOT NULL, graph_iri TEXT NOT NULL,
                event_id INTEGER NOT NULL, verified_at TEXT NOT NULL,
                PRIMARY KEY (repository_url, graph_iri, event_id)
            )
        """)
        db.execute("""
            INSERT INTO cv_credit_publication_receipts
                (repository_url, graph_iri, event_id, verified_at)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(repository_url, graph_iri, event_id) DO NOTHING
        """, (destination.repository_url, destination.graph_iri, event_id,
              datetime.now(timezone.utc).isoformat()))


def publish_credit_provenance(*, store, destination, event_id: int, actor_id: str):
    """Publish one committed ledger event and its relationships in one GraphDB change."""
    expected = _committed_credit_projection(store, event_id)
    result = dict(event_id=event_id, financial_committed=True, provenance_status="pending")
    try:
        status = _credit_publication_status(expected, destination.retrieve())
        if status == "pending" and expected:
            destination.apply_change(additions=expected, removals=Graph(), actor_id=actor_id)
            status = _credit_publication_status(expected, destination.retrieve())
        result["provenance_status"] = status
    except (ConnectionError, TimeoutError, PersistenceUnavailableError, CommitOutcomeUnconfirmedError):
        # Leave the ledger intact. A retry reads committed evidence before writing.
        return result
    if status == "synchronized":
        _acknowledge_credit_publication(store, destination, event_id)
    return result


def sync_credit_provenance(*, store, event_id: int, graph):
    """Replay one committed credit event into the caller's RDF graph.

    Stable resource identities and RDF set semantics make repeated additions
    idempotent. Always derive the triples from SQLite, even after a restart.
    """
    expected = _committed_credit_projection(store, event_id)
    result = dict(event_id=event_id, financial_committed=True, provenance_status="pending")
    try:
        for triple in expected:
            if triple not in graph:
                graph.add(triple)
        result["provenance_status"] = _credit_publication_status(expected, graph)
    except (ConnectionError, TimeoutError):
        return result
    return result


def _require_provenance_operator(operator_id, customer_account_id, authorize):
    if (not isinstance(operator_id, str) or not operator_id.strip()
            or not isinstance(customer_account_id, str) or not customer_account_id.strip()
            or not callable(authorize) or authorize(operator_id, customer_account_id) is not True):
        raise PermissionError("Credit provenance operation is not authorized")


_LOT_STATE_EVENTS = {"credit_lot_held", "credit_lot_expired", "credit_lot_removed"}


def _publication_exception(event_id, kind):
    """Classify events without an RDF projector. Lot states already affect the balance."""
    if kind in _LOT_STATE_EVENTS:
        return None
    return {"event_id": event_id,
            "kind": "reconciliation_required" if kind == "reconciliation_required" else "unsupported"}


def recover_credit_provenance(*, store, graph, customer_account_id, operator_id, authorize):
    """Recover supported credit events for one account using a trusted authorization check.

    Progress covers the events present at the start of this pass. Recheck the
    actual graph on every pass, since a prior write may have stopped mid-event.
    """
    _require_provenance_operator(operator_id, customer_account_id, authorize)

    return _recover_credit_events(
        store, customer_account_id,
        lambda key: sync_credit_provenance(store=store, graph=graph, event_id=key),
    )


def recover_credit_publications(*, store, destination, customer_account_id, operator_id, authorize):
    """Replay committed ledger work without a receipt for this GraphDB destination."""
    _require_provenance_operator(operator_id, customer_account_id, authorize)
    return _recover_credit_events(
        store, customer_account_id,
        lambda key: publish_credit_provenance(
            store=store, destination=destination, event_id=key, actor_id=operator_id),
        destination=destination,
    )


def _recover_credit_events(store, customer_account_id, publish, *, destination=None):
    # Before the first successful publication every ledger event is outstanding.
    # Close the discovery connection before any remote transaction begins.
    with _projection_db(store) as db:
        query = """
            SELECT h.event_id, h.document FROM cv_credit_history AS h
            WHERE json_extract(h.document, '$.customer_account_id') = ?
        """
        params = [customer_account_id]
        if destination is not None and db.execute("""
            SELECT 1 FROM sqlite_master
            WHERE type='table' AND name='cv_credit_publication_receipts'
        """).fetchone():
            query += """
                AND NOT EXISTS (
                    SELECT 1 FROM cv_credit_publication_receipts AS r
                    WHERE r.repository_url=? AND r.graph_iri=? AND r.event_id=h.event_id
                )
            """
            params.extend((destination.repository_url, destination.graph_iri))
        rows = db.execute(query + " ORDER BY h.event_id", params)
        event_ids = []
        unresolved = []
        for key, document in rows:
            event = json.loads(document)
            kind = event.get("kind") or event.get("event_type")
            if _credit_projector(kind) is not None:
                event_ids.append(key)
                continue
            issue = _publication_exception(key, kind)
            if issue is None:
                continue
            # Only the authorized operator receives the provider references.
            if kind == "reconciliation_required":
                for field in ("payment_id", "refund_id", "dispute_id", "resolution_event_id"):
                    if field in event:
                        issue[field] = event[field]
            unresolved.append(issue)

    total = len(event_ids) + len(unresolved)
    synchronized = 0
    for event_id in event_ids:
        try:
            result = publish(event_id)
        except _GrantEvidenceConflict:
            # Projection failed before publication. Keep foreign account details private.
            unresolved.append({"event_id": event_id, "kind": "conflicting"})
            continue
        if result["provenance_status"] == "synchronized":
            synchronized += 1
    progress = {
        "total": total,
        "synchronized": synchronized,
        "pending": total - synchronized,
    }
    if unresolved:
        progress["unresolved"] = unresolved
    return progress


def reconcile_credit_provenance(*, store, graph, customer_account_id):
    """Compare an authorized account's ledger snapshot with RDF, without repairs."""
    _, report = _reconciled_graph(store, graph, customer_account_id)
    return report


def _account_provenance_nodes(graph, customer_account_id):
    """Follow direct account links and purchased issuances through their purchases."""
    account = _financial_resource("account", customer_account_id)
    candidates = set(graph.subjects(_FIN.account, account))
    for purchase in tuple(candidates):
        if (purchase, RDF.type, _FIN.CreditPurchase) in graph:
            candidates.update(graph.subjects(_FIN.purchase, purchase))
    return candidates


def _reconciled_graph(store, graph, customer_account_id, _db=None):
    from app.services.account_cycle_validation import account_credit_balance, now

    expected = Graph()
    events = {}
    issues = []
    blocked = set()
    as_of = now()
    with _projection_db(store, _db) as db:
        if not db.in_transaction:
            db.execute("BEGIN")
        available = account_credit_balance(db, customer_account_id).available
        rows = db.execute("""
            SELECT event_id, document FROM cv_credit_history
            WHERE json_extract(document, '$.customer_account_id')=? ORDER BY event_id
        """, (customer_account_id,))
        for key, document in rows:
            event = json.loads(document)
            kind = event.get("kind") or event.get("event_type")
            lot = event.get("lot_id") or event.get("validation_credit_lot_id")
            if kind in _LOT_STATE_EVENTS:
                blocked.add(lot)
            if (kind == "introductory_credits_granted" and event.get("expires_at")
                    and as_of >= datetime.fromisoformat(event["expires_at"])):
                blocked.add(lot)
            project = _credit_projector(kind)
            if project is None:
                issue = _publication_exception(key, kind)
                if issue is not None:
                    issues.append(issue)
                continue
            project(store=store, event_id=key, graph=expected, _db=db)
            subject, = expected.subjects(_FIN.ledgerEventId, Literal(key))
            effect = _FIN.availableDelta if kind in _CHANGE_RULES else _FIN.creditQuantity
            events[key] = (subject, effect, lot)

    # Use the same account boundary in both directions. Keep canonical subjects
    # from SQLite in scope even when their RDF account links are damaged.
    candidates = _account_provenance_nodes(graph, customer_account_id)
    candidates.update(subject for subject, _, _ in events.values())
    rdf_available = 0
    for key, (subject, effect, lot) in events.items():
        # The corrected link can be visible before the final audit marker.
        # Follow only this account's ledger subjects and keep audit details private.
        if any((audit, RDF.type, _FIN.ProvenanceCorrection) not in graph
               for audit in graph.subjects(_FIN.correctedEvent, subject)):
            issues.append({"kind": "incomplete_correction", "event_id": key})
        matches = candidates.intersection(graph.subjects(_FIN.ledgerEventId, Literal(key)))
        if not matches:
            issues.append({"kind": "missing", "event_id": key})
            continue
        if len(matches) > 1:
            issues.append({"kind": "duplicate", "event_id": key})
        # Count a canonical event only once, even if a second subject claims its ID.
        purchase = expected.value(subject, _FIN.purchase)
        if (subject in matches and purchase is not None
                and set(graph.objects(subject, _FIN.purchase)) != {purchase}):
            # Report the relationship without disclosing the substituted resource.
            issues.append({"kind": "conflicting", "event_id": key, "field": "purchase"})
        elif subject not in matches or any(
            set(graph.objects(subject, predicate)) != set(expected.objects(subject, predicate))
            for predicate in expected.predicates(subject)
        ):
            issues.append({"kind": "conflicting", "event_id": key})
        # Follow only the purchase established by SQLite, never a substituted RDF link.
        if purchase is not None and (subject, _FIN.purchase, purchase) in graph:
            ids = set(graph.objects(purchase, _FIN.purchaseId))
            if ids != set(expected.objects(purchase, _FIN.purchaseId)):
                issue = {"kind": "conflicting" if ids else "missing",
                         "event_id": key, "field": "purchase_id"}
                if len(ids) > 1:
                    issue["reason"] = "ambiguous"
                issues.append(issue)
        if subject in matches and lot not in blocked:
            values = list(graph.objects(subject, effect))
            if len(values) == 1 and isinstance(values[0], Literal) and type(values[0].value) is int:
                rdf_available += values[0].value

    # Purchases and other account-linked resources need no ledger event ID.
    event_types = (_FIN.PurchasedCreditIssuance, _FIN.ComplimentaryGrant, _FIN.CreditChange)
    for node in sorted(candidates, key=str):
        identities = list(graph.objects(node, _FIN.ledgerEventId))
        if not identities and any((node, RDF.type, kind) in graph for kind in event_types):
            issues.append({"kind": "missing_ledger_event_id", "subject": str(node)})
        for identity in identities:
            if not isinstance(identity, Literal) or type(identity.value) is not int:
                issues.append({"kind": "unmatched", "subject": str(node)})
            elif identity.value not in events:
                issues.append({"kind": "unmatched", "event_id": identity.value})

    if rdf_available != available:
        issues.append({"kind": "balance_mismatch"})
    return expected, {"ledger_available": available, "rdf_available": rdf_available, "discrepancies": issues}


def correct_credit_provenance(*, store, graph, customer_account_id, operator_id,
                              authorize, discrepancy, predicate):
    """Repair a credit-origin link in the caller's graph using committed evidence."""
    _require_provenance_operator(operator_id, customer_account_id, authorize)
    event_id = discrepancy.get("event_id")
    kind = discrepancy.get("kind")
    if (predicate != _FIN.creditOrigin or kind not in ("conflicting", "incomplete_correction")
            or type(event_id) is not int or event_id <= 0):
        raise ValueError("Expected a conflicting credit-origin relationship")

    # Never accept the replacement value or subject from the caller.
    expected = Graph()
    with _projection_db(store) as db:
        db.execute("BEGIN")
        if not db.execute("""
            SELECT 1 FROM cv_credit_history WHERE event_id=?
            AND json_extract(document, '$.customer_account_id')=?
        """, (event_id, customer_account_id)).fetchone():
            raise ValueError("No matching account event")
        project_credit_change(store=store, event_id=event_id, graph=expected, _db=db)

    subject, origin = next(expected.subject_objects(_FIN.creditOrigin))
    identity = Literal(event_id)
    candidates = _account_provenance_nodes(graph, customer_account_id)
    if (candidates.intersection(graph.subjects(_FIN.ledgerEventId, identity)) != {subject}
            or set(graph.objects(subject, _FIN.ledgerEventId)) != {identity}
            or set(graph.objects(subject, _FIN.account)) != set(expected.objects(subject, _FIN.account))):
        raise ValueError("Missing or ambiguous credit event identity")
    previous = set(graph.objects(subject, predicate))
    audits = set(graph.subjects(_FIN.correctedEvent, subject))
    pending = {node for node in audits if (node, RDF.type, _FIN.ProvenanceCorrection) not in graph}
    replay = not pending and previous == {origin}
    if replay or pending or kind == "incomplete_correction":
        # A lost acknowledgement leaves no audit ID with the caller. Never guess
        # between multiple completed corrections for the same operator and link.
        matches = pending
        if replay:
            matches = {node for node in audits
                       if (node, _FIN.operatorId, Literal(operator_id)) in graph
                       and (node, _FIN.correctedPredicate, predicate) in graph
                       and (node, _FIN.correctedValue, origin) in graph}
        if len(matches) != 1:
            raise ValueError("Missing or ambiguous matching correction")
        audit, = matches
        prefix = str(_financial_resource("correction", customer_account_id, event_id)) + "/"
        if not isinstance(audit, URIRef) or not str(audit).startswith(prefix):
            raise ValueError("Correction outside the account event")

        def single(field):
            values = set(graph.objects(audit, field))
            if len(values) != 1:
                raise ValueError("Missing or ambiguous correction evidence")
            return next(iter(values))

        actor = single(_FIN.operatorId)
        timestamp = single(_FIN.correctedAt)
        recorded = set(graph.objects(audit, _FIN.previousValue))
        if (single(_FIN.correctedEvent) != subject
                or single(_FIN.correctedPredicate) != predicate
                or single(_FIN.correctedValue) != origin
                or not isinstance(actor, Literal) or not str(actor).strip()
                or not isinstance(timestamp, Literal) or not isinstance(timestamp.value, datetime)
                or single(_FIN.discrepancyKind) != Literal("incorrect" if recorded else "missing")
                or not previous.issubset(recorded | {origin})):
            raise ValueError("Correction evidence does not match the ledger or current link")
        if replay:
            return audit
        # Resume the original audit without changing its attribution.
    else:
        audit = _financial_resource("correction", customer_account_id, event_id, uuid4())
        evidence = [
            (_FIN.correctedEvent, subject),
            (_FIN.operatorId, Literal(operator_id)),
            (_FIN.correctedAt, Literal(datetime.now(timezone.utc))),
            (_FIN.correctedPredicate, predicate),
            (_FIN.discrepancyKind, Literal("incorrect" if previous else "missing")),
            (_FIN.correctedValue, origin),
        ]
        evidence.extend((_FIN.previousValue, value) for value in previous)
        # Preserve the old evidence before removing any link. Mark completion last.
        for field, value in evidence:
            graph.add((audit, field, value))
        if not all((audit, field, value) in graph for field, value in evidence):
            raise RuntimeError("Correction evidence could not be verified")
    graph.add((subject, predicate, origin))
    if (subject, predicate, origin) not in graph:
        raise RuntimeError("Authoritative credit origin could not be verified")
    for value in previous - {origin}:
        graph.remove((subject, predicate, value))
    if set(graph.objects(subject, predicate)) != {origin}:
        raise RuntimeError("Credit origin correction could not be verified")
    graph.add((audit, RDF.type, _FIN.ProvenanceCorrection))
    if (audit, RDF.type, _FIN.ProvenanceCorrection) not in graph:
        raise RuntimeError("Correction completion could not be verified")
    return audit


def inspect_credit_provenance(*, store, graph, customer_account_id, user_id):
    '''Return a read-only financial view for a caller-authenticated user ID.'''
    with _projection_db(store) as db:
        db.execute("BEGIN")
        roles = db.execute('''
            SELECT m.role FROM entry_memberships m
            JOIN entry_accounts a USING (customer_account_id)
            JOIN entry_users u USING (user_account_id)
            WHERE m.customer_account_id=? AND m.user_account_id=?
              AND a.active=1 AND m.active=1 AND u.phone_verified=1
        ''', (customer_account_id, user_id))
        activity = CustomerAccountActivity.VIEW_CREDIT_BALANCES_AND_LEDGER_ACTIVITY
        for (role,) in roles:
            membership = CustomerAccountMembership(
                human_user_id=user_id, customer_account_id=customer_account_id,
                role=CustomerAccountRole(role), active=True,
            )
            decision = authorize_customer_activity(membership, customer_account_id, activity)
            if decision.result is AuthorizationResult.ALLOWED:
                break
        else:
            raise PermissionError("Financial history access denied")

        expected, report = _reconciled_graph(store, graph, customer_account_id, db)
        # A ledger review can remain open even when the graph is current.
        reviews = db.execute("""
            SELECT event_id FROM cv_credit_history
            WHERE json_extract(document, '$.customer_account_id')=?
              AND json_extract(document, '$.kind')='reconciliation_required'
              AND json_extract(document, '$.status')='unresolved'
            ORDER BY event_id
        """, (customer_account_id,))
        report["unresolved_reviews"] = [key for (key,) in reviews]

    # Follow only links reconstructed from this account's ledger. The supplied
    # graph can be incomplete or contain unrelated accounts and private data.
    rows = []
    for node, key in expected.subject_objects(_FIN.ledgerEventId):
        quantity = expected.value(node, _FIN.creditQuantity).toPython()
        row = {"event_id": key.toPython(), "quantity": quantity}
        if (node, RDF.type, _FIN.PurchasedCreditIssuance) in expected:
            purchase = expected.value(node, _FIN.purchase)
            row.update(kind="purchased_credits_issued", available_delta=quantity,
                       purchase_id=str(expected.value(purchase, _FIN.purchaseId)))
        elif (node, RDF.type, _FIN.ComplimentaryGrant) in expected:
            offer = expected.value(node, _FIN.offer)
            row.update(kind="introductory_credits_granted", available_delta=quantity)
            if offer is not None:
                row["offer_version"] = str(expected.value(offer, _FIN.offerVersion))
            else:
                onboarding = expected.value(node, _FIN.onboardingEvent)
                row["source"] = ("invitation" if (onboarding, RDF.type, _FIN.InvitationActivation)
                                 in expected else "signup")
        else:
            origin = expected.value(node, _FIN.creditOrigin)
            row.update(kind=str(expected.value(node, _FIN.changeKind)),
                       origin_event_id=expected.value(origin, _FIN.ledgerEventId).toPython(),
                       operation_id=str(expected.value(node, _FIN.operationId)),
                       available_delta=expected.value(node, _FIN.availableDelta).toPython())
        rows.append(row)

    if not report["discrepancies"] and any(triple not in graph for triple in expected):
        report["discrepancies"].append({"kind": "missing_related_evidence"})
    complete = not report["discrepancies"]
    return {**report, "freshness": "current" if complete else "incomplete",
            "events": sorted(rows, key=lambda row: row["event_id"])}
