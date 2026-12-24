"""IT-99R2S4. Refuse production sources before the QA importer runs."""
from unittest.mock import Mock

import pytest
from rdflib import Literal, URIRef

from app import railway_storage
from tests.test_it_99_r2_s1_verify_distinct_persistent_stores import inventory


@pytest.mark.parametrize("source_kind", ["database", "report_archive", "repository_backup"])
def test_restrict_qa_data_to_synthetic_fixtures(inventory, source_kind):
    qa = railway_storage.bind_storage(environment="qa", inventory=inventory)
    store = qa.sqlite(qa.sqlite_path)
    rdf = qa.graphdb(qa.repository_url, graph_iri="urn:uad:test:customers")
    with store.connection() as db:
        db.execute("INSERT INTO entry_accounts VALUES ('fixture', 'Synthetic QA', 1)")
    triple = (URIRef("urn:fixture"), URIRef("urn:label"), Literal("Synthetic QA"))
    rdf.retrieve().add(triple)

    # The importer is the only operation that can read the requested source.
    importer = Mock(side_effect=AssertionError("Production import attempted"))
    refresh = getattr(railway_storage, "refresh_qa", None)
    assert callable(refresh), "Missing QA refresh policy for synthetic fixtures"
    with pytest.raises(PermissionError):
        refresh(binding=qa, source_environment="production",
                source_kind=source_kind, importer=importer)
    importer.assert_not_called()

    with qa.sqlite(qa.sqlite_path).connection() as db:
        rows = db.execute("SELECT * FROM entry_accounts").fetchall()
        assert [tuple(row) for row in rows] == [("fixture", "Synthetic QA", 1)]
    assert set(rdf.retrieve()) == {triple}