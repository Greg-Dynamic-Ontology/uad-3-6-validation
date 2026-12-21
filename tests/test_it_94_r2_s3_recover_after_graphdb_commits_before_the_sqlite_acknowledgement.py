"""IT-94R2S3. Stop the publisher after GraphDB commit, before SQLite success."""
import os
from pathlib import Path
import subprocess
import sys

from rdflib import Graph, RDF

from app.adapters.customer_rdf_store import CustomerRdfStore
from app.adapters.customer_validation_store import CustomerValidationStore
from app.services import validation_credits as credits
from tests.test_it_64_r3_s1_commit_related_resources_together import (
    _normalized_strings, customer_test_repository_url,
)
from tests.test_it_67_r1_s1_offer_approved_credit_packages import ACCOUNT_ID, USER_ID, billing_client
from tests.test_it_84_r1_s1_represent_a_purchased_credit_issuance_in_rdf import FIN
from tests.test_it_92_r1_s1_interrupt_each_write_of_a_financial_transition import (
    MERCHANT_ACCOUNT_ID, purchase, snapshot,
)


def test_recover_after_graphdb_commits_before_the_sqlite_acknowledgement(customer_test_repository_url, purchase):
    order = purchase.prepare()
    assert purchase.capture(order).is_success
    path = purchase.store.path
    committed = snapshot(path)
    (event_id, _), = committed["cv_credit_history"]
    expected = Graph()
    credits.project_purchased_credit_issuance(store=purchase.store, event_id=event_id, graph=expected)
    issuance, = expected.subjects(RDF.type, FIN.PurchasedCreditIssuance)
    related, = expected.objects(issuance, FIN.purchase)
    assert str(expected.value(related, FIN.purchaseId)) == order["purchase_id"]

    iri = "urn:uad:test:it64:r3:s1:customer"
    observer = CustomerRdfStore(customer_test_repository_url, iri)
    original = observer.retrieve()
    assert not original
    # Terminate only the child, after the adapter has received a successful COMMIT.
    child = """
import os
import sys
from pathlib import Path
from app.adapters.customer_rdf_store import CustomerRdfStore
from app.adapters.customer_validation_store import CustomerValidationStore
from app.services.validation_credits import publish_credit_provenance

class StopAfterCommit(CustomerRdfStore):
    def apply_change(self, **kwargs):
        super().apply_change(**kwargs)
        os._exit(73)

path, repository, iri, key = sys.argv[1:]
publish_credit_provenance(store=CustomerValidationStore(Path(path)), event_id=int(key),
                          destination=StopAfterCommit(repository, iri),
                          actor_id="urn:uad:test:publisher:original")
"""
    stopped = subprocess.run(
        [sys.executable, "-c", child, str(path), customer_test_repository_url, iri, str(event_id)],
        cwd=Path(__file__).resolve().parents[1], env=dict(os.environ, UAD_CUSTOMER_STORE=str(path)),
        capture_output=True, text=True, timeout=120,
    )
    assert stopped.returncode == 73, stopped.stderr
    durable = set(_normalized_strings(expected))
    assert set(_normalized_strings(observer.retrieve())) == durable
    assert snapshot(path) == committed

    reads = []

    class Replacement(CustomerRdfStore):
        def retrieve(self):
            evidence = super().retrieve()
            reads.append(set(_normalized_strings(evidence)))
            return evidence

        def apply_change(self, **kwargs):
            raise AssertionError("The original GraphDB commit must not be repeated")

    recover = getattr(credits, "recover_credit_publications", None)
    assert callable(recover), "IT-94R2S3: missing restart discovery and durable SQLite acknowledgement"

    def restart():
        return recover(
            store=CustomerValidationStore(path), destination=Replacement(customer_test_repository_url, iri),
            customer_account_id=ACCOUNT_ID, operator_id="urn:uad:test:publisher:replacement",
            authorize=lambda actor, owner: actor == "urn:uad:test:publisher:replacement" and owner == ACCOUNT_ID,
        )

    # No event ID is passed to the replacement. It must discover the outstanding issuance.
    progress = restart()
    assert reads and all(data == durable for data in reads)
    assert progress["total"] == progress["synchronized"] == 1
    assert progress["pending"] == 0
    acknowledged = snapshot(path)
    assert acknowledged != committed, "Synchronization must survive reopening SQLite"
    for table, rows in committed.items():
        assert acknowledged[table] == rows
    assert restart()["total"] == 0
    assert snapshot(path) == acknowledged
    assert set(_normalized_strings(observer.retrieve())) == durable
