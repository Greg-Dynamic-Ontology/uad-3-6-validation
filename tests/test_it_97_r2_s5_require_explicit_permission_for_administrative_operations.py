"""IT-97R2S5: A billing persona alone cannot authorize invoice access."""

from app.adapters.customer_validation_store import CustomerValidationStore
from app.services.customer_accounts import CustomerAccountRole
from tests.test_it_67_r1_s1_offer_approved_credit_packages import (
    ACCOUNT_ID, IDENTITY_ID, USER_ID, billing_client,
)


def test_require_explicit_permission_for_administrative_operations(
    billing_client, tmp_path, monkeypatch,
):
    from app.api import customer_validation_entry as entry

    store = CustomerValidationStore()
    assert store.path.parent == tmp_path.resolve()
    monkeypatch.setattr(entry, "_verified_identity",
                        lambda request: {"id": IDENTITY_ID, "email_verified": True})
    invoice_id = "invoice-97-private"
    with store.connection() as db:
        db.execute("UPDATE entry_memberships SET role=? WHERE user_account_id=? AND customer_account_id=?",
                   (CustomerAccountRole.REVIEWER.value, USER_ID, ACCOUNT_ID))
        db.execute("INSERT INTO persona_assignments VALUES (?, 'billing_administrator', ?, 1)",
                   (USER_ID, ACCOUNT_ID))
        db.execute("""INSERT INTO account_invoices
                      (invoice_id, customer_account_id, amount_cents, currency)
                      VALUES (?, ?, 50000, 'USD')""", (invoice_id, ACCOUNT_ID))

    def get_invoice():
        return billing_client.get(f"/account/invoices/{invoice_id}",
                                  params={"customer_account_id": ACCOUNT_ID})

    denied = get_invoice()
    assert denied.status_code == 403, denied.text
    assert invoice_id not in denied.text
    assert "50000" not in denied.text

    with store.connection() as db:
        db.execute("INSERT INTO entry_memberships VALUES (?, ?, ?, 1)",
                   (ACCOUNT_ID, USER_ID, CustomerAccountRole.BILLING_ADMINISTRATOR.value))

    allowed = get_invoice()
    assert allowed.status_code == 200, allowed.text
    invoice = allowed.json()
    assert invoice["invoice_id"] == invoice_id
    assert invoice["customer_account_id"] == ACCOUNT_ID
    assert invoice["amount_cents"] == 50000
    assert invoice["currency"] == "USD"
    assert "no-store" in allowed.headers["cache-control"]

    with store.connection() as db:
        db.execute("INSERT INTO entry_accounts VALUES ('other', 'Other company', 1)")
        db.execute("INSERT INTO account_invoices VALUES ('foreign', 'other', 12345, 'USD')")
    foreign = billing_client.get("/account/invoices/foreign",
                                 params={"customer_account_id": ACCOUNT_ID})
    assert foreign.status_code == 404
    assert "12345" not in foreign.text

    with store.connection() as db:
        db.execute("""UPDATE entry_memberships SET active=0
                      WHERE customer_account_id=? AND user_account_id=? AND role=?""",
                   (ACCOUNT_ID, USER_ID, CustomerAccountRole.BILLING_ADMINISTRATOR.value))
    assert get_invoice().status_code == 403
