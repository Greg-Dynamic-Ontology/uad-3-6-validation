"""IT-93R1S1. Recover an invitation grant and its debit from committed evidence."""
from datetime import datetime, timedelta, timezone
from urllib.parse import unquote

from rdflib import Graph, Literal, RDF

from app.adapters.customer_validation_store import CustomerValidationStore
from app.services import validation_credits as credits
from app.services.account_cycle_validation import CreditRepository, CycleStore
from app.services.customer_invitations import CustomerInvitationTerms, issue_customer_invitation
from tests.test_it_79_r3_s2_recover_interrupted_onboarding import customer, DETAILS, EMAIL, ORIGIN
from tests.test_it_84_r1_s1_represent_a_purchased_credit_issuance_in_rdf import FIN
from tests.test_it_92_r1_s1_interrupt_each_write_of_a_financial_transition import snapshot


def test_recover_an_invitation_grant_after_restart(customer):
    client, ledger, _ = customer
    store = ledger.store
    invitation = issue_customer_invitation(
        store, recipient_email=EMAIL, recipient_name=DETAILS["display_name"],
        issued_by="authorized-admin", now=datetime.now(timezone.utc),
        terms=CustomerInvitationTerms(grant_credits=7, lifetime=timedelta(days=14)),
    )
    response = client.post(
        "/invitations/activate", headers={"Origin": ORIGIN, "Sec-Fetch-Site": "same-origin"},
        json={**DETAILS, "invitation_id": invitation.invitation_id,
              "activation_code": invitation.activation_code},
    )
    assert response.status_code in (200, 201)
    account = response.json()["customer_account_id"]
    actor = response.json()["user_account_id"]
    assert ledger.available_credits(account) == 7
    with store.connection() as db:
        db.execute("BEGIN IMMEDIATE")
        assert not db.execute("SELECT 1 FROM customer_signup_grants").fetchone()
        lot_id, quantity = db.execute(
            "SELECT lot_id, granted_credits FROM customer_invitation_activations "
            "WHERE invitation_id=? AND customer_account_id=? AND user_account_id=?",
            (invitation.invitation_id, account, actor),
        ).fetchone()
        assert quantity == 7
        source = f"invitation:{invitation.invitation_id}"
        lot = credits.ValidationCreditLot(lot_id, account, source, quantity)
        repo = CreditRepository(db, validation_cycle_id="cycle-93")
        credits.consume_validation_credit(lot, actor, repo, repo)

    path = store.path
    committed = snapshot(path)
    (grant_id, _), (debit_id, _) = committed["cv_credit_history"]
    assert not any("payment" in table or "purchase" in table for table in committed)
    assert ledger.available_credits(account) == 6

    # Reopen the database and rebuild an empty destination without the original lot object.
    graph = Graph()
    for attempt in range(2):
        reopened = CustomerValidationStore(path)
        progress = credits.recover_credit_provenance(
            store=reopened, graph=graph, customer_account_id=account, operator_id="operator-93",
            authorize=lambda operator, target: operator == "operator-93" and target == account,
        )
        assert progress == {"total": 2, "synchronized": 2, "pending": 0}
        grant, = graph.subjects(RDF.type, FIN.ComplimentaryGrant)
        activation, = graph.objects(grant, FIN.onboardingEvent)
        assert (activation, RDF.type, FIN.InvitationActivation) in graph
        assert set(graph.objects(activation, FIN.onboardingEventId)) == {Literal(source)}
        assert set(graph.objects(grant, FIN.lotId)) == {Literal(lot_id)}
        assert set(graph.objects(grant, FIN.ledgerEventId)) == {Literal(grant_id)}
        assert set(graph.objects(grant, FIN.creditQuantity)) == {Literal(7)}
        debit, = graph.subjects(RDF.type, FIN.CreditChange)
        assert set(graph.objects(debit, FIN.changeKind)) == {Literal("validation_credit_consumed")}
        assert set(graph.objects(debit, FIN.ledgerEventId)) == {Literal(debit_id)}
        assert set(graph.objects(debit, FIN.creditQuantity)) == {Literal(1)}
        assert set(graph.objects(debit, FIN.creditOrigin)) == {grant}
        assert not set(graph.subjects(RDF.type, FIN.ProviderPayment))
        assert not set(graph.subjects(RDF.type, FIN.CreditPurchase))
        allowed = {Literal(value) for value in (
            account, source, lot_id, grant_id, debit_id, 7, 1, -1, "cycle-93", "validation_credit_consumed",
        )}
        assert {obj for obj in graph.objects() if isinstance(obj, Literal)} <= allowed
        evidence = unquote(graph.serialize(format="nt"))
        assert invitation.activation_code not in evidence and EMAIL not in evidence
        assert "licenseNumber" not in evidence
        report = credits.reconcile_credit_provenance(store=reopened, graph=graph, customer_account_id=account)
        assert report["discrepancies"] == []
        assert report["ledger_available"] == report["rdf_available"] == 6
        assert CycleStore(reopened).available_credits(account) == 6
        assert snapshot(path) == committed
        if attempt == 0:
            first = set(graph)
        else:
            assert set(graph) == first
