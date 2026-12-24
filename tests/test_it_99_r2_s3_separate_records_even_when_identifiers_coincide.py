"""IT-99R2S3. Publish a committed QA debit through the deployment binding."""
from rdflib import Literal, RDF, URIRef

from app.railway_storage import bind_storage
from app.services.account_cycle_validation import CreditRepository, CycleStore
from tests.test_it_84_r1_s1_represent_a_purchased_credit_issuance_in_rdf import FIN
from tests.test_it_99_r2_s1_verify_distinct_persistent_stores import inventory


GRAPH = "urn:uad:test:customers"


def reopen(environment, inventory):
    binding = bind_storage(environment=environment, inventory=inventory)
    store = binding.sqlite(binding.sqlite_path)
    graph = binding.graphdb(binding.repository_url, graph_iri=GRAPH).retrieve()
    return binding, store, graph


def snapshot(store, graph):
    with store.connection() as db:
        return tuple(tuple(tuple(row) for row in db.execute(f"SELECT * FROM {table}"))
                     for table in ("cv_credit_lots", "cv_credit_history", "cv_submissions",
                                   "cv_results", "account_validation_cycles")), frozenset(graph)


def test_separate_records_even_when_identifiers_coincide(inventory):
    for env in ("production", "qa"):
        _, store, graph = reopen(env, inventory)
        CycleStore(store).initialize()
        with store.connection() as db:
            db.execute("INSERT INTO entry_accounts VALUES ('acct', ?, 1)", (env,))
            db.execute("INSERT INTO account_validation_cycles VALUES ('cycle', 'acct', 'open')")
            db.execute("INSERT INTO cv_cycles VALUES ('cycle', '{}')")
            db.execute("INSERT INTO cv_submissions VALUES ('report', 'cycle', '{}', ?)", (env.encode(),))
            db.execute("INSERT INTO cv_credit_lots VALUES ('lot', 'acct', 'signup', 3)")
            CreditRepository(db).record(kind="introductory_credits_granted",
                                        customer_account_id="acct", lot_id="lot", quantity=3)
        graph.add((URIRef("urn:report"), URIRef("urn:source"), Literal(env)))

    _, prod, prod_graph = reopen("production", inventory)
    before = snapshot(prod, prod_graph)
    qa, store, graph = reopen("qa", inventory)
    with store.connection() as db:
        db.execute("""INSERT INTO cv_results VALUES
                      ('result', 'cycle', 'run', '{"submission_id":"report","passed":true}')""")
        db.execute("UPDATE cv_credit_lots SET remaining=remaining-1 WHERE lot_id='lot'")
        CreditRepository(db, validation_cycle_id="cycle").record(
            event_type="validation_credit_consumed", customer_account_id="acct",
            validation_credit_lot_id="lot", actor_id="fixture", quantity=1)
        event_id = db.execute("SELECT last_insert_rowid()").fetchone()[0]

    # Derive expected evidence independently of the deployment's destination selection.
    from app.services.validation_credits import project_credit_change
    from rdflib import Graph
    expected = Graph()
    project_credit_change(store=store, event_id=event_id, graph=expected)
    debit, = expected.subjects(RDF.type, FIN.CreditChange)
    assert (debit, FIN.availableDelta, Literal(-1)) in expected

    publish = getattr(qa, "publish_credit_provenance", None)
    assert callable(publish), "Missing deployment-bound RDF synchronization for committed credits"
    publish(event_id=event_id, graph_iri=GRAPH, actor_id="fixture")
    assert set(expected) <= set(graph)
    assert snapshot(prod, prod_graph) == before

    committed = snapshot(store, graph)
    _, restarted, derived = reopen("qa", inventory)
    assert snapshot(restarted, derived) == committed
    with restarted.connection() as db:
        assert db.execute("SELECT remaining FROM cv_credit_lots WHERE lot_id='lot'").fetchone()[0] == 2
        assert db.execute("SELECT COUNT(*) FROM cv_credit_history").fetchone()[0] == 2
        assert db.execute("SELECT json_extract(document,'$.submission_id') FROM cv_results "
                          "WHERE result_id='result'").fetchone()[0] == "report"