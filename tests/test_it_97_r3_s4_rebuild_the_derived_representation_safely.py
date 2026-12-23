"""IT-97R3S4: Rebuild the derived representation safely."""

import pytest
from fastapi import HTTPException, Request
from rdflib import Graph, Namespace, RDF, URIRef

from app.adapters.customer_validation_store import CustomerValidationStore
from tests.test_it_67_r1_s1_offer_approved_credit_packages import (
    ACCOUNT_ID, IDENTITY_ID, USER_ID, billing_client,
)


PERSONA = Namespace("urn:uad:persona:")


def active_assignment(scope):
    node = URIRef(f"urn:uad:assignment:{USER_ID}:access_administrator:{scope}")
    return {
        (node, RDF.type, PERSONA.ActiveAssignment),
        (node, PERSONA.identity, URIRef(f"urn:uad:user:{USER_ID}")),
        (node, PERSONA.persona, PERSONA.access_administrator),
        (node, PERSONA.scope, URIRef(f"urn:uad:account:{scope}")),
    }


def test_rebuild_the_derived_representation_safely(billing_client, tmp_path, monkeypatch):
    from app.api import customer_validation_entry as entry

    store = CustomerValidationStore()
    assert store.path.parent == tmp_path.resolve()
    monkeypatch.setenv("UAD_DEPLOYMENT_ENVIRONMENT", "test")
    monkeypatch.setattr(entry, "_verified_identity", lambda request: {
        "id": IDENTITY_ID, "email_verified": True, "session_token": "private-session-marker",
    })
    with store.connection() as db:
        db.execute("INSERT INTO entry_accounts VALUES ('old', 'Previous client', 1)")
        db.executemany("INSERT INTO persona_assignments VALUES (?, 'access_administrator', ?, ?)",
                       [(USER_ID, ACCOUNT_ID, 1), (USER_ID, "old", 0)])
        db.execute("INSERT INTO account_permission_grants VALUES (?, 'old', 'test:manage_access', 1)",
                   (USER_ID,))

    # Simulate recovery with a stale relationship and no pending events to replay.
    graph = Graph()
    for triple in active_assignment("old"):
        graph.add(triple)
    expected = active_assignment(ACCOUNT_ID)
    for _ in range(2):
        store.sync_persona_assignments(graph)
        # Only stable identifiers and active links belong in this dedicated graph.
        # This also rejects duplicate nodes, credentials, tokens and stale links.
        assert set(graph) == expected

    # Active RDF without a SQLite grant cannot authorize. Nor can a forged
    # active RDF link override a revoked SQLite assignment with a retained grant.
    for triple in active_assignment("old"):
        graph.add(triple)
    for scope in (ACCOUNT_ID, "old"):
        with pytest.raises(HTTPException) as denied:
            entry.require_account_permission(
                Request({"type": "http", "headers": []}),
                customer_account_id=scope, permission="manage_access",
            )
        assert denied.value.status_code == 403
