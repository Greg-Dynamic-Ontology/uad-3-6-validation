"""Customer-account-owned validation credit services."""

from __future__ import annotations

import json
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from typing import Iterable, Mapping, Protocol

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


def request_credit_refund(
    *, store, customer_account_id: str, actor_id: str, purchase_id: str,
    lot_id: str, quantity: int, idempotency_key: str, provider,
) -> dict:
    """Reserve purchased units before dispatch. Only verified evidence settles them."""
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
        held = dict(**request, payment_id=payment, issuance_event_id=issuance[0],
                    amount_cents=amount, currency="USD", status="held",
                    held_at=datetime.now(timezone.utc).isoformat())
        for field in ("merchant_account_id", "merchant_environment"):
            held[field] = purchase.get(field)
            if getattr(provider, field, held[field]) != held[field]:
                raise ValueError("Refund provider does not match originating merchant")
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
