"""IT-93R1S3. Isolate an inconsistent invitation and recover the next purchase."""
from datetime import datetime, timedelta, timezone
import json

from rdflib import Graph, Literal, RDF

from app.adapters.customer_validation_store import CustomerValidationStore
from app.api import customer_validation_entry as entry
from app.services import customer_invitations as invites, validation_credits as credits
from app.services.account_cycle_validation import CycleStore
from tests.test_it_67_r1_s1_offer_approved_credit_packages import ACCOUNT_ID, USER_ID, billing_client
from tests.test_it_67_r2_s3_reuse_checkout_when_purchase_request_is_retried import _accepted_quote, _checkout
from tests.test_it_67_r3_s1_credit_confirmed_package_purchase_exactly_once import CaptureProvider
from tests.test_it_84_r1_s1_represent_a_purchased_credit_issuance_in_rdf import FIN
from tests.test_it_92_r1_s1_interrupt_each_write_of_a_financial_transition import snapshot


MERCHANT_ACCOUNT_ID = CaptureProvider.merchant_account_id


def test_reject_inconsistent_invitation_without_abandoning_later_events(billing_client, monkeypatch, tmp_path):
    store = CustomerValidationStore()
    assert store.path == (tmp_path / "customer-validation.sqlite3").resolve()
    ledger = CycleStore(store)
    ledger.initialize()
    monkeypatch.setenv("UAD_ACTIVATION_MAX_FAILURES", "3")
    monkeypatch.setenv("UAD_ACTIVATION_WINDOW_SECONDS", "60")
    now = datetime.now(timezone.utc)
    email = "recipient93@example.test"
    invitation = invites.issue_customer_invitation(
        store, recipient_email=email, recipient_name="Casey Morgan", issued_by="authorized-admin",
        now=now, terms=invites.CustomerInvitationTerms(grant_credits=7, lifetime=timedelta(days=14)),
    )
    activation = invites.activate_customer_invitation(
        store, activation_code=invitation.activation_code, now=now + timedelta(seconds=1),
        identity=invites.SignedInIdentity("recipient93", email, True),
        onboarding_data=invites.InvitationOnboardingData(
            display_name="Casey Morgan", phone_number="12025550179", account_type="solo",
            account_information=dict(display_name="Morgan Appraisal", primary_contact_name="Casey Morgan",
                                     primary_contact_email=email),
        ),
    )
    owner = activation.customer_account_id
    other = ACCOUNT_ID
    assert owner != other and ledger.available_credits(owner) == 7
    with store.connection() as db:
        db.execute("INSERT INTO entry_memberships VALUES (?, ?, ?, 1)",
                   (owner, USER_ID, "billing administrator"))

    provider = CaptureProvider()
    monkeypatch.setattr(entry, "_checkout_provider", provider)
    quote = _accepted_quote(billing_client, account=owner)
    checkout = _checkout(billing_client, quote, "checkout-93")
    assert checkout.is_success, checkout.text
    order = checkout.json()
    payment = dict(customer_account_id=owner, event_id="evt93", payment_id="pi93", status="captured",
                   purchase_id=order["purchase_id"], checkout_id=order["checkout_id"],
                   merchant_environment=provider.merchant_environment, merchant_account_id=MERCHANT_ACCOUNT_ID,
                   amount_cents=210000, currency="USD")
    response = billing_client.post("/payment-notifications", content=json.dumps(payment),
                                   headers={"Payment-Signature": "synthetic-verified-r3s1"})
    assert response.status_code == 200
    # Corrupt only the activation association. Both ledger events still belong to the owner.
    with store.connection() as db:
        assert db.execute(
            "UPDATE customer_invitation_activations SET customer_account_id=? "
            "WHERE invitation_id=? AND customer_account_id=?",
            (other, invitation.invitation_id, owner),
        ).rowcount == 1
    committed = snapshot(store.path)
    (grant_id, grant_doc), (purchase_id, purchase_doc) = committed["cv_credit_history"]
    assert grant_id < purchase_id
    assert json.loads(grant_doc)["customer_account_id"] == json.loads(purchase_doc)["customer_account_id"] == owner
    assert ledger.available_credits(owner) == 507 and ledger.available_credits(other) == 0

    expected = Graph()
    credits.project_purchased_credit_issuance(store=store, event_id=purchase_id, graph=expected)
    graph = Graph()
    for _ in range(2):
        progress = credits.recover_credit_provenance(
            store=CustomerValidationStore(store.path), graph=graph, customer_account_id=owner,
            operator_id="operator93", authorize=lambda actor, account: actor == "operator93" and account == owner,
        )
        assert progress["total"] == 2 and progress["synchronized"] == progress["pending"] == 1
        unresolved, = progress["unresolved"]
        assert unresolved["event_id"] == grant_id
        assert other not in json.dumps(progress)
        assert set(graph) == set(expected)
        issuance, = graph.subjects(RDF.type, FIN.PurchasedCreditIssuance)
        assert set(graph.objects(issuance, FIN.ledgerEventId)) == {Literal(purchase_id)}
        assert ledger.available_credits(owner) == 507 and ledger.available_credits(other) == 0
        assert snapshot(store.path) == committed
        assert provider.verified == [payment]
