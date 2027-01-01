"""IT-100R14S1: classify accepted submissions from server-authenticated facts.

Proposed persistence/projection contract:
* cv_submissions.document contains origin and actor_id for the particular
  accepted submission (not just its enclosing validation cycle).
* The authenticated account context identifies human/service principals.
  Service identities are stable codes, not caller-supplied origin labels.
* CycleStore.sync_submission_origins(graph) rebuilds the RDF representation
  from SQLite, independently of the environment in effect at rebuild time.
  Use UAD ontology terms and PROV attribution, with stable submission and
  actor IRIs.

The five examples exercise the actual HTTP submission and SQLite lifecycle.
Authentication itself is supplied as a trusted post-authentication context;
service grant enforcement belongs to IT-100R15. The validation engine and
governed coverage are synthetic because classification does not depend on
the appraisal's findings. No GraphDB, WorkOS, live host or payment is used.
"""
from hashlib import sha256
import json
import socket
import sqlite3
from contextlib import closing
from threading import local
from urllib.parse import quote
from uuid import uuid4

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest
from rdflib import Graph, Namespace, RDF, URIRef


ACCOUNT = "it100-r14s1-account"
HUMAN = "it100-r14s1-human"
DEPLOYMENT_RUNNER = "UAD_DEPLOYMENT_TEST_RUNNER"
REGRESSION_RUNNER = "UAD_REGRESSION_TEST_RUNNER"
UAD = Namespace("https://dynamicontology.com/uad36/ontology#")
PROV = Namespace("http://www.w3.org/ns/prov#")


def _isolate_network(monkeypatch):
    """Block connections except stdlib socketpair's internal loopback.

    On Windows, asyncio's in-process event loop may create a socketpair
    with a short-lived local TCP listener. That is not a request to any
    application or external service. Permit only the internal connection
    during the original socketpair call, in that same thread.
    """
    pairing = local()
    original_pair = socket.socketpair

    def internal_pair(*args, **kwargs):
        previous = getattr(pairing, "active", False)
        pairing.active = True
        try:
            return original_pair(*args, **kwargs)
        finally:
            pairing.active = previous

    def guard(original):
        def connect(sock, address):
            if (getattr(pairing, "active", False)
                    and isinstance(address, tuple)
                    and address[0] in ("127.0.0.1", "::1")):
                return original(sock, address)
            raise AssertionError("SETUP: this test must not use a live network.")

        return connect

    monkeypatch.setattr(socket, "socketpair", internal_pair)
    monkeypatch.setattr(socket.socket, "connect", guard(socket.socket.connect))
    monkeypatch.setattr(socket.socket, "connect_ex", guard(socket.socket.connect_ex))


@pytest.mark.parametrize(
    "environment, actor_type, actor_id, expected_origin",
    [
        pytest.param("production", "human", HUMAN, "CUSTOMER", id="customer"),
        pytest.param("qa", "human", HUMAN, "QA_MANUAL", id="manual-qa-tester"),
        pytest.param("qa", "service", DEPLOYMENT_RUNNER, "DEPLOYMENT_TEST",
                     id="deployment-runner"),
        pytest.param("test", "service", REGRESSION_RUNNER, "REGRESSION_TEST",
                     id="regression-harness"),
        pytest.param("development", "human", HUMAN, "DEVELOPER_TEST",
                     id="local-developer"),
    ],
)
def test_record_the_server_derived_origin(
    tmp_path, monkeypatch, environment, actor_type, actor_id, expected_origin,
):
    path = (tmp_path / "it100-r14s1.sqlite3").resolve()
    monkeypatch.setenv("UAD_CUSTOMER_STORE", str(path))
    monkeypatch.setenv("UAD_DEPLOYMENT_ENVIRONMENT", environment)
    monkeypatch.setenv("UAD_CREDIT_CONSUMPTION_ORDER", "purchased_first")

    _isolate_network(monkeypatch)

    from app.adapters.customer_validation_store import CustomerValidationStore
    from app.api import customer_validation_entry as entry
    from app.models.validation import ValidationRun
    from app.services import account_cycle_validation as cycles

    store = CustomerValidationStore()
    assert store.path == path, "SETUP: only the disposable test store may be used."
    ledger = cycles.CycleStore(store)
    ledger.initialize()
    with store.connection() as db:
        db.execute("INSERT INTO entry_accounts VALUES (?, ?, 1)",
                   (ACCOUNT, "Synthetic classification account"))
        # Provision only a human user for the human examples. A service
        # principal is not a human account or a surrogate WorkOS identity.
        if actor_type == "human":
            db.execute("INSERT INTO entry_users VALUES (?, ?, ?, ?, 1)",
                       (actor_id, "synthetic-human", "Synthetic user", "13035550123"))
            db.execute("INSERT INTO entry_memberships VALUES (?, ?, 'validator', 1)",
                       (ACCOUNT, actor_id))
        db.execute("INSERT INTO cv_credit_lots VALUES (?, ?, ?, 1)",
                   ("it100-r14s1-lot", ACCOUNT, "synthetic-credit"))

    # This is the trusted server-side output of authentication, not data in
    # the request. It contains no precomputed origin. Keep the real account
    # selection and submission/credit/retention path.
    def authenticated_context(request):
        assert request.query_params["customer_account_id"] == ACCOUNT
        context = {
            "user_account_id": actor_id,
            "actor_type": actor_type,
            "accounts": [{"customer_account_id": ACCOUNT, "can_validate": True}],
        }
        if actor_type == "service":
            context["service_identity"] = actor_id
        return context

    monkeypatch.setattr(entry, "_account_context", authenticated_context)

    # A small synthetic document has the subject address needed by ordinary
    # new-cycle acceptance. No real appraisal or governed XML file is used.
    xml = (
        f'<MESSAGE xmlns="{cycles.NAMESPACE}">'
        '<PROPERTY ValuationUseType="SubjectProperty"><ADDRESS>'
        '<AddressLineText>1 Synthetic Way</AddressLineText>'
        '</ADDRESS></PROPERTY></MESSAGE>'
    )
    package = "synthetic.xml"
    digest = sha256(xml.encode("utf-8")).hexdigest()
    schema_digest = sha256(b"synthetic-schema").hexdigest()
    rules_digest = sha256(b"synthetic-constraints").hexdigest()
    rule = "synthetic-rule"
    selected = {
        "schema": {"sha256": schema_digest, "version": "synthetic"},
        "constraint_sets": [{"source_sha256": rules_digest,
                             "evaluated_rule_ids": [rule]}],
        "evaluation_scope": {},
    }
    monkeypatch.setattr(cycles, "current_coverage", lambda: selected)
    calls = []

    def validate(request):
        assert request.package_name == package
        assert request.xml_text == xml
        calls.append(request.package_name)
        return ValidationRun(
            run_id=str(uuid4()), package_name=package, source_sha256=digest,
            investor_scope="both", summary={}, processing_status="completed",
            data_validation_stage="COMPLETED", passed=True,
            schema={
                "schema_name": "synthetic-schema", "schema_version": "synthetic",
                "sha256": schema_digest, "well_formed": True, "schema_valid": True,
            },
            coverage={
                "source_rule_count": 1, "selected_rule_ids": [rule],
                "evaluated_rule_ids": [rule], "not_evaluated": [],
                "unselected_rule_ids": [], "complete": True,
                "constraint_set": {
                    "version": "synthetic", "source_document": "synthetic.xlsx",
                    "source_sheet": "synthetic", "sha256": rules_digest,
                },
            },
        )

    monkeypatch.setattr(cycles.validation_service, "validate", validate)
    app = FastAPI()
    app.state.configuration_file = cycles.ROOT / "config/configuration.ttl"
    app.include_router(entry.router)
    with TestClient(app) as client:
        response = client.post(
            "/validation-cycles",
            params={"customer_account_id": ACCOUNT},
            headers={"Idempotency-Key": uuid4().hex},
            json={"customer_account_id": ACCOUNT, "package_name": package,
                  "xml_text": xml},
        )
    assert response.status_code == 201, (
        f"SETUP: authorized synthetic submission was not accepted: HTTP {response.status_code}."
    )
    assert response.json()["customer_account_id"] == ACCOUNT
    cycle_id = response.json()["validation_cycle_id"]
    assert calls == [package], "SETUP: ordinary validation must have executed once."

    def committed_submission():
        # Fresh read-only connection: do not derive attribution from the
        # request, an in-memory response, or the enclosing cycle's actor.
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
            rows = db.execute(
                """SELECT submission_id, document, content
                   FROM cv_submissions WHERE cycle_id=?""",
                (cycle_id,),
            ).fetchall()
        assert len(rows) == 1, "SETUP: expected exactly one accepted submission."
        submission_id, document, content = rows[0]
        assert content == xml.encode("utf-8")
        record = json.loads(document)
        assert record["validation_submission_id"] == submission_id
        return submission_id, record

    submission_id, record = committed_submission()
    assert record.get("origin") == expected_origin, (
        f"IT-100R14S1: {actor_type} in {environment} must store "
        f"origin {expected_origin} on the accepted submission; "
        f"found {record.get('origin')!r}."
    )
    assert record.get("actor_id") == actor_id, (
        "SQLite must attribute this submission to the authenticated principal."
    )

    # Rebuild in a different environment with no request context. RDF must
    # project the original committed facts rather than classify them anew.
    monkeypatch.setenv("UAD_DEPLOYMENT_ENVIRONMENT",
                       "test" if environment != "test" else "production")
    rebuilt = cycles.CycleStore(CustomerValidationStore())
    project = getattr(rebuilt, "sync_submission_origins", None)
    assert callable(project), (
        "IT-100R14S1 requires CycleStore.sync_submission_origins(graph) "
        "to derive submission attribution from SQLite."
    )
    graph = Graph()
    project(graph)
    subject = URIRef(f"urn:uad:submission:{quote(submission_id, safe='')}")
    actor_prefix = "urn:uad:user:" if actor_type == "human" else "urn:uad:service:"
    actor = URIRef(actor_prefix + quote(actor_id, safe=""))
    assert (subject, RDF.type, UAD.ValidationSubmission) in graph
    assert set(graph.objects(subject, UAD.submissionOrigin)) == {UAD[expected_origin]}
    assert set(graph.objects(subject, PROV.wasAttributedTo)) == {actor}
    assert committed_submission() == (submission_id, record), (
        "The RDF rebuild must not modify the authoritative submission."
    )
