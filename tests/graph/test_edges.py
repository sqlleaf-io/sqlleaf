from sqlleaf.models.node.base import EdgeSubtype, EdgeType
from tests.new_fixtures import holder as holder

DIALECT = "postgres"


def test__column_to_column_edge_is_direct_identity(holder):
    sql = """
    INSERT INTO fruit.processed (name) SELECT name FROM fruit.raw;
    """
    h = holder(sql=sql, dialect=DIALECT, with_tables=True)

    assert h.paths == [["column[fruit.raw.name]", "column[fruit.processed.name]"]]
    assert len(h.edges) == 1
    assert h.edges[0].type == EdgeType.DIRECT
    assert h.edges[0].subtype == EdgeSubtype.IDENTITY


def test__function_edges_are_not_tagged(holder):
    sql = """
    INSERT INTO fruit.processed (name) SELECT upper(name) FROM fruit.raw;
    """
    h = holder(sql=sql, dialect=DIALECT, with_tables=True)

    assert len(h.edges) == 2
    for edge in h.edges:
        assert edge.type is None
        assert edge.subtype is None


def test__edge_to_dict_includes_type_and_subtype_only_when_set(holder):
    sql = """
    INSERT INTO fruit.processed (name, kind) SELECT name, upper(kind) FROM fruit.raw;
    """
    h = holder(sql=sql, dialect=DIALECT, with_tables=True)

    tagged = [e.to_dict() for e in h.edges if e.type is not None]
    untagged = [e.to_dict() for e in h.edges if e.type is None]

    assert len(tagged) == 1
    assert tagged[0]["type"] == "DIRECT"
    assert tagged[0]["subtype"] == "IDENTITY"
    assert len(untagged) == 2
    assert all("type" not in d and "subtype" not in d for d in untagged)
