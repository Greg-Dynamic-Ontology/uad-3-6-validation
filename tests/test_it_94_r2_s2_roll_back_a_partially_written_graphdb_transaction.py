"""IT-94R2S2. Publish the complete issuance through one GraphDB transaction."""
from contextlib import closing
import sqlite3
from urllib.parse import parse_qs, urlsplit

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


def test_roll_back_a_partially_written_graphdb_transaction(customer_test_repository_url, purchase):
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
    actions = []

    class ObservedStore(CustomerRdfStore):
        fail = True

        def _request(self, method, url, **kwargs):
            parsed = urlsplit(url)
            action = parse_qs(parsed.query).get("action", [""])[0]
            if method == "POST" and parsed.path.endswith("/transactions"):
                with closing(sqlite3.connect(path, timeout=0)) as independent:
                    independent.execute("BEGIN IMMEDIATE")
                    independent.rollback()
                actions.append("begin")
            response = super()._request(method, url, **kwargs)
            if "/transactions/" in parsed.path:
                if method == "DELETE":
                    actions.append("rollback")
                elif action == "COMMIT":
                    actions.append("commit")
                elif action == "ADD":
                    actions.append("write")
                    assert set(observer.retrieve()) == set(original)
                    if self.fail:
                        raise ConnectionError("Injected failure after GraphDB accepted the first write")
            return response

        def retrieve(self):
            data = super().retrieve()
            if "commit" in actions:
                actions.append("readback")
            return data

    writer = ObservedStore(customer_test_repository_url, iri)
    publish = getattr(credits, "publish_credit_provenance", None)
    assert callable(publish), "IT-94R2S2: missing transactional GraphDB credit publisher"

    def attempt():
        return publish(store=CustomerValidationStore(path), destination=writer, event_id=event_id,
                       actor_id="urn:uad:test:publisher:it94")

    assert attempt()["provenance_status"] == "pending"
    assert actions == ["begin", "write", "rollback"]
    assert set(observer.retrieve()) == set(original)
    assert snapshot(path) == committed

    actions.clear()
    writer.fail = False
    assert attempt()["provenance_status"] == "synchronized"
    assert actions.count("begin") == actions.count("commit") == 1
    assert actions.index("begin") < actions.index("write") < actions.index("commit") < actions.index("readback")
    assert "rollback" not in actions
    assert set(_normalized_strings(observer.retrieve())) == set(_normalized_strings(expected))
    after = snapshot(path)
    for table in ("cv_credit_history", "cv_credit_lots", "payment_credit_issuances", "credit_purchases"):
        assert after[table] == committed[table]
