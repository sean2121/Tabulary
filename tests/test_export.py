"""What a draft exports: only approved or database-derived terms, subclasses with their condition, links as SKOS."""
import rdflib
from rdflib.namespace import OWL, RDF, RDFS, SKOS

from server import drafts as D

NS = rdflib.Namespace("http://example.org/ontology/v1/")
SDO = rdflib.Namespace("https://schema.org/")


def graph(draft_id):
    return rdflib.Graph().parse(data=D.export_ttl(draft_id), format="turtle")


def test_owl_parses_and_has_the_classes(draft):
    g = graph(draft)
    classes = {str(s).rsplit("/", 1)[-1] for s in g.subjects(RDF.type, OWL.Class)}
    assert {"Product", "Supplier", "FrozenProduct"} <= classes


def test_value_subclass_in_owl_and_mapping(draft):
    assert (NS.FrozenProduct, RDFS.subClassOf, NS.Product) in graph(draft)
    assert "\"storage_class\" = 'FROZEN'" in D.export_obda(draft)


def test_relations_in_review_are_not_exported(draft):
    assert not list(graph(draft).subjects(RDF.type, OWL.ObjectProperty))
    with D.db() as c:
        c.execute("UPDATE draft_items SET status='approved' WHERE draft_id=? AND kind='objprop'", (draft,))
    assert len(list(graph(draft).subjects(RDF.type, OWL.ObjectProperty))) == 10


def test_rejected_term_is_not_exported(draft):
    assert (NS.brand, RDF.type, OWL.DatatypeProperty) in graph(draft)
    with D.db() as c:
        c.execute("UPDATE draft_items SET status='rejected' WHERE draft_id=? AND name='brand'", (draft,))
    assert (NS.brand, None, None) not in graph(draft)


def test_only_approved_links_are_exported(draft):
    g = graph(draft)
    assert (NS.Product, SKOS.exactMatch, SDO.Product) in g
    assert (NS.Supplier, SKOS.closeMatch, rdflib.URIRef("http://purl.org/goodrelations/v1#BusinessEntity")) in g
    assert (None, None, SDO.price) not in g  # still proposed
