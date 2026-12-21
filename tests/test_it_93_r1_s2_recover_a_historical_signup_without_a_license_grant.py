"""IT-93R1S2. Recover a historical signup without applying modern offer terms."""
from datetime import datetime, timezone
import json

from rdflib import Graph, Literal, RDF

from app import main
from app.adapters.customer_validation_store import CustomerValidationStore
from app.services import customer_invitations as onboarding, validation_credits as credits
from app.services.account_cycle_validation import CycleStore
from tests.test_it_84_r1_s1_represent_a_purchased_credit_issuance_in_rdf import FIN
from tests.test_it_92_r1_s1_interrupt_each_write_of_a_financial_transition import snapshot


def test_recover_a_historical_signup_without_a_license_grant(tmp_path, monkeypatch):
    path = tmp_path / "legacy-signup.sqlite3"
    store = CustomerValidationStore(path)
    CycleStore(store).initialize()
    email = "legacy93@example.test"
    signup = onboarding.complete_customer_signup(
        store, identity=onboarding.SignedInIdentity("legacy-user-93", email, True),
        onboarding_data=onboarding.InvitationOnboardingData(
            display_name="Casey Morgan", phone_number="12025550179", account_type="solo",
            account_information=dict(display_name="Legacy Appraisal",
                                     primary_contact_name="Casey Morgan", primary_contact_email=email),
        ),
        grant_credits=7, now=datetime(2023, 1, 1, tzinfo=timezone.utc),
    )
    account = signup.customer_account_id
    source = f"signup:{signup.user_account_id}"
    committed = snapshot(path)
    assert "appraiser_license_grants" not in committed
    (event_id, document), = committed["cv_credit_history"]
    event = json.loads(document)
    assert event["source"] == "signup" and event["customer_account_id"] == account
    assert not {"license_number", "issuing_state", "offer_version", "expires_at"}.intersection(event)
    lot = event["lot_id"]
    assert committed["cv_credit_lots"] == [(lot, account, source, 7)]
    with store.connection() as db:
        assert tuple(db.execute(
            "SELECT user_account_id, customer_account_id, lot_id, granted_credits FROM customer_signup_grants"
        ).fetchone()) == (signup.user_account_id, account, lot, 7)

    monkeypatch.setattr(main.app.state, "introductory_offer", None, raising=False)
    monkeypatch.setattr(main.app.state, "_introductory_offer_versions", {}, raising=False)
    main.configure_introductory_offer(main.app, dict(
        version="current-93", grant_credits=19, eligibility="verified_appraiser", expiration="never",
    ))
    reopened = CustomerValidationStore(path)
    assert CycleStore(reopened).available_credits(account) == 7
    graph = Graph()
    for _ in range(2):
        result = credits.sync_credit_provenance(store=reopened, event_id=event_id, graph=graph)
        assert result["provenance_status"] == "synchronized"
        grant, = graph.subjects(RDF.type, FIN.ComplimentaryGrant)
        origin, = graph.objects(grant, FIN.onboardingEvent)
        assert set(graph.objects(origin, FIN.onboardingEventId)) == {Literal(source)}
        assert set(graph.objects(grant, FIN.lotId)) == {Literal(lot)}
        assert set(graph.objects(grant, FIN.ledgerEventId)) == {Literal(event_id)}
        assert set(graph.objects(grant, FIN.creditQuantity)) == {Literal(7)}
        assert not set(graph.objects(grant, FIN.offer))
        assert not any(token in graph.serialize(format="nt").lower()
                       for token in ("license", "offerversion", "current-93", "expir"))
        report = credits.reconcile_credit_provenance(store=reopened, graph=graph, customer_account_id=account)
        assert report["discrepancies"] == []
        assert report["ledger_available"] == report["rdf_available"] == 7
        assert snapshot(path) == committed
