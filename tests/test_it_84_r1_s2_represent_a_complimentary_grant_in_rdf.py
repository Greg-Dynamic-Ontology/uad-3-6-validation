"""IT-84R1S2. Which approved offer and onboarding event funded this grant?

Proposed read-only RDF contract. A legacy signup reference in the lot's
payment_id column identifies onboarding, never a payment or revenue.
"""
from io import BytesIO
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

from fastapi.testclient import TestClient
from rdflib import Graph, Literal, RDF, URIRef

from app import main
from app.adapters.customer_validation_store import CustomerValidationStore
from app.services import validation_credits
from app.services.account_cycle_validation import CycleStore
from tests.test_it_80_r1_s3_issue_complimentary_grant_without_creating_payment import (
    DETAILS, HEADERS, NUMBER, ORIGIN, PASSWORD, assert_no_payment_records, ledger,
)
from tests.test_it_84_r1_s1_represent_a_purchased_credit_issuance_in_rdf import FIN


def test_represent_a_complimentary_grant_in_rdf(tmp_path, monkeypatch):
    quantity = 11
    path = tmp_path / "license.sqlite3"
    for key, value in {
        "UAD_CUSTOMER_STORE": str(path),
        "UAD_DEPLOYMENT_ENVIRONMENT": "test",
        "UAD_ACTIVATION_MAX_FAILURES": "3",
        "UAD_ACTIVATION_WINDOW_SECONDS": "60",
        "WORKOS_CLIENT_ID": "client_test_it85",
        "WORKOS_API_KEY": "sk_test_it85",
        "WORKOS_COOKIE_PASSWORD": PASSWORD,
        "WORKOS_REDIRECT_URI": ORIGIN + "/auth/callback",
    }.items():
        monkeypatch.setenv(key, value)
    for name in ("workos_identity_account_links", "user_accounts", "companies",
                 "authorized_company_ids_by_workos_user"):
        monkeypatch.setattr(main.app.state, name, {})

    cycles = CycleStore()
    assert cycles.store.path == path.resolve()
    cycles.initialize()

    def available(*args, **kwargs):
        response = BytesIO(b'{"head":{"vars":["id"]},"results":{"bindings":[]}}')
        response.status = 200
        return response

    def load_session(*, session_data, cookie_password):
        assert cookie_password == PASSWORD
        assert session_data == "first"
        user = {"id": f"user_{session_data}", "email": f"{session_data}@example.test",
                "email_verified": True}
        return SimpleNamespace(authenticate=lambda: SimpleNamespace(authenticated=True, user=user))

    workos = Mock()
    workos.return_value.user_management.load_sealed_session.side_effect = load_session
    monkeypatch.setattr(main, "WorkOSClient", workos)
    monkeypatch.setattr(main.customer_rdf_store, "urlopen", available)
    offer = {
        "version": f"it80-synthetic-v{quantity}",
        "grant_credits": quantity,
        "eligibility": "verified_appraiser",
        "expiration": "never",
    }
    monkeypatch.setattr(main.app.state, "introductory_offer", None, raising=False)
    monkeypatch.setattr(main.app.state, "_introductory_offer_versions", {}, raising=False)
    main.configure_introductory_offer(main.app, offer)

    def lookup(license_number, issuing_state):
        assert license_number == NUMBER and issuing_state == "CO"
        return {"license_number": NUMBER, "issuing_state": issuing_state, "status": "active",
                "name": DETAILS["display_name"], "record_reference": f"urn:asc:{uuid4().hex}"}

    registry = SimpleNamespace(lookup=lookup)
    monkeypatch.setattr(main.app.state, "asc_registry", registry, raising=False)

    def signup(client):
        client.cookies.set(main.SESSION_COOKIE_NAME, "first")
        return client.post("/account/setup", headers=HEADERS, json={"user_data": {
            **DETAILS, "account_type": "solo", "primary_contact_email": "first@example.test",
            "license_number": NUMBER, "issuing_state": "CO",
        }})

    with TestClient(main.app, base_url=ORIGIN, follow_redirects=False) as client:
        provider = Mock()
        monkeypatch.setattr(main.customer_validation_entry, "_checkout_provider", provider)
        response = signup(client)
        assert response.status_code == 201

    before = ledger(path)
    (grant,), (lot,), (event,) = before
    assert event["kind"] == "introductory_credits_granted"
    assert event["offer_version"] == offer["version"]
    assert grant["lot_id"] == lot["lot_id"] == event["lot_id"]
    assert event["quantity"] == grant["granted_credits"] == quantity
    assert event["onboarding_event"] == lot["payment_id"] == "signup:" + grant["user_account_id"]
    assert_no_payment_records(path)
    store = CustomerValidationStore(path)
    with store.connection() as db:
        (event_id,), = db.execute("SELECT event_id FROM cv_credit_history")

    project = getattr(validation_credits, "project_complimentary_grant", None)
    assert callable(project), "IT-84R1S2: missing complimentary-grant RDF projection"
    graph = Graph()
    project(store=store, event_id=event_id, graph=graph)

    def one(subject, predicate):
        value, = graph.objects(subject, predicate)
        return value

    credit, = graph.subjects(RDF.type, FIN.ComplimentaryGrant)
    assert one(credit, FIN.ledgerEventId) == Literal(event_id)
    assert one(credit, FIN.lotId) == Literal(grant["lot_id"])
    assert one(credit, FIN.creditQuantity) == Literal(quantity)
    account = one(credit, FIN.account)
    source = one(credit, FIN.onboardingEvent)
    approved = one(credit, FIN.offer)
    nodes = {credit, account, source, approved}
    assert len(nodes) == 4 and all(isinstance(node, URIRef) for node in nodes)
    assert one(account, FIN.accountId) == Literal(grant["customer_account_id"])
    assert one(source, FIN.onboardingEventId) == Literal(event["onboarding_event"])
    assert one(approved, FIN.offerVersion) == Literal(offer["version"])
    for kind in (FIN.ProviderPayment, FIN.CapturedPayment, FIN.MerchantRevenue,
                 FIN.CreditPurchase, FIN.PurchasedCreditIssuance):
        assert not list(graph.subjects(RDF.type, kind))
    for predicate in (FIN.payment, FIN.paymentId, FIN.purchase, FIN.amountCents,
                      FIN.currency, FIN.capturedPayment, FIN.merchantRevenue):
        assert not list(graph.triples((None, predicate, None)))
    rebuilt = Graph()
    project(store=CustomerValidationStore(path), event_id=event_id, graph=rebuilt)
    assert set(rebuilt) == set(graph)
    assert ledger(path) == before
    assert_no_payment_records(path)
    assert not provider.mock_calls
