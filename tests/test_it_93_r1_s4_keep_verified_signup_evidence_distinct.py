"""IT-93R1S4. A verified grant cannot become a historical signup on evidence loss."""
from datetime import datetime, timezone
import json
from types import SimpleNamespace

import pytest
from rdflib import Graph

from app.adapters.customer_validation_store import CustomerValidationStore
from app.services import customer_invitations as onboarding, validation_credits as credits
from app.services.account_cycle_validation import CycleStore
from tests.test_it_92_r1_s1_interrupt_each_write_of_a_financial_transition import snapshot


@pytest.mark.parametrize("damage", ["mismatched-license", "missing-license-grant"])
def test_keep_verified_signup_evidence_distinct(tmp_path, damage):
    path = tmp_path / "verified.sqlite3"
    store = CustomerValidationStore(path)
    ledger = CycleStore(store)
    ledger.initialize()
    email = "verified93@example.test"
    offer = dict(version="original-93", grant_credits=11, eligibility="verified_appraiser", expiration="never")

    def lookup(license_number, issuing_state):
        return dict(license_number=license_number, issuing_state=issuing_state, status="active",
                    name="Casey Morgan", record_reference="urn:asc:93")

    signup = onboarding.register_customer_without_offer(
        store, identity=onboarding.SignedInIdentity("verified93", email, True),
        onboarding_data=onboarding.InvitationOnboardingData(
            display_name="Casey Morgan", phone_number="12025550179", account_type="solo",
            account_information=dict(display_name="Morgan Appraisal", primary_contact_name="Casey Morgan",
                                     primary_contact_email=email),
        ),
        now=datetime.now(timezone.utc), license_pair=("0008521", "CO"),
        registry=SimpleNamespace(lookup=lookup), offer=offer,
    )
    account = signup.customer_account_id
    assert signup.verification_status == "verified" and signup.granted_credits == 11
    (event_id, document), = snapshot(path)["cv_credit_history"]
    event = json.loads(document)
    assert event["offer_version"] == offer["version"]
    assert event["license_number"] == "0008521"
    assert event["lot_id"] == signup.grant_lot_id
    valid = Graph()
    credits.project_complimentary_grant(store=store, event_id=event_id, graph=valid)
    assert len(valid) > 0

    with store.connection() as db:
        if damage == "mismatched-license":
            sql = "UPDATE appraiser_license_grants SET license_number='0008522' WHERE lot_id=?"
        else:
            sql = "DELETE FROM appraiser_license_grants WHERE lot_id=?"
        assert db.execute(sql, (signup.grant_lot_id,)).rowcount == 1

    before = snapshot(path)
    graph = Graph()
    progress = credits.recover_credit_provenance(
        store=CustomerValidationStore(path), graph=graph, customer_account_id=account,
        operator_id="operator93", authorize=lambda actor, target: actor == "operator93" and target == account,
    )
    assert progress["total"] == progress["pending"] == 1
    assert progress["synchronized"] == 0
    issue, = progress["unresolved"]
    assert issue["event_id"] == event_id and issue["kind"] == "conflicting"
    assert len(graph) == 0
    assert ledger.available_credits(account) == 11
    assert snapshot(path) == before
