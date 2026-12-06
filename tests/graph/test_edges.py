import pytest

from tests.new_fixtures import holder as holder

DIALECT = "postgres"

# TODO: iterate over edges in order of their arg_index, if defined


def edge_structure(h) -> list[dict]:
    structure = []
    for e in h.edges:
        entry = {
            "source": e.parent.friendly_name,
            "target": e.child.friendly_name,
            "type": e.to_dict()["type"],
            "subtype": e.to_dict()["subtype"],
        }
        if e.arg_index is not None:
            entry["arg_index"] = e.arg_index
        structure.append(entry)
    return sorted(structure, key=lambda d: (d["source"], d["target"]))


def test__edge_to_dict_includes_type_and_subtype(holder):
    sql = """
    INSERT INTO fruit.processed (name, kind) SELECT name, upper(kind) FROM fruit.raw;
    """
    h = holder(sql=sql, dialect=DIALECT, with_tables=True)

    structure = edge_structure(h)
    assert structure == [
        {
            "source": "column[fruit.raw.kind]",
            "target": "function[UPPER]",
            "type": "DIRECT",
            "subtype": "TRANSFORMATION",
            "arg_index": 0,
        },
        {
            "source": "column[fruit.raw.name]",
            "target": "column[fruit.processed.name]",
            "type": "DIRECT",
            "subtype": "IDENTITY",
        },
        {
            "source": "function[UPPER]",
            "target": "column[fruit.processed.kind]",
            "type": "DIRECT",
            "subtype": "IDENTITY",
        },
    ]


def test__column_to_column_edge_is_direct_identity(holder):
    sql = """
    INSERT INTO fruit.processed (name) SELECT name FROM fruit.raw;
    """
    h = holder(sql=sql, dialect=DIALECT, with_tables=True)

    structure = edge_structure(h)
    assert structure == [
        {
            "source": "column[fruit.raw.name]",
            "target": "column[fruit.processed.name]",
            "type": "DIRECT",
            "subtype": "IDENTITY",
        },
    ]


def test__function_edges_are_tagged_as_transformation(holder):
    sql = """
    INSERT INTO fruit.processed (name) SELECT upper(name) FROM fruit.raw;
    """
    h = holder(sql=sql, dialect=DIALECT, with_tables=True)

    structure = edge_structure(h)

    assert structure == [
        {
            "source": "column[fruit.raw.name]",
            "target": "function[UPPER]",
            "type": "DIRECT",
            "subtype": "TRANSFORMATION",
            "arg_index": 0,
        },
        {
            "source": "function[UPPER]",
            "target": "column[fruit.processed.name]",
            "type": "DIRECT",
            "subtype": "IDENTITY",
        },
    ]


def test__aggregation_function_argument_edge_is_tagged_as_aggregation(holder):
    sql = """
    INSERT INTO fruit.processed (amount) SELECT sum(age) FROM fruit.raw;
    """
    h = holder(sql=sql, dialect=DIALECT, with_tables=True)

    structure = edge_structure(h)
    assert structure == [
        {
            "source": "column[fruit.raw.age]",
            "target": "function[SUM]",
            "type": "DIRECT",
            "subtype": "AGGREGATION",
            "arg_index": 0,
        },
        {
            "source": "function[SUM]",
            "target": "column[fruit.processed.amount]",
            "type": "DIRECT",
            "subtype": "IDENTITY",
        },
    ]


def test__aggregation_function_literal_argument_edge_is_tagged_as_aggregation(holder):
    sql = """
    INSERT INTO fruit.processed (amount) SELECT sum(1) FROM fruit.raw;
    """
    h = holder(sql=sql, dialect=DIALECT, with_tables=True)

    structure = edge_structure(h)
    assert structure == [
        {
            "source": "function[SUM]",
            "target": "column[fruit.processed.amount]",
            "type": "DIRECT",
            "subtype": "IDENTITY",
        },
        {
            "source": "literal[1]",
            "target": "function[SUM]",
            "type": "DIRECT",
            "subtype": "AGGREGATION",
            "arg_index": 0,
        },
    ]


# TODO: Skipped until the ADD (+) function is supported
# def test__repeated_aggregation_function_edges_are_tagged_as_aggregation(holder):
#     sql = """
#     INSERT INTO fruit.processed (amount) SELECT sum(age) + sum(1) FROM fruit.raw;
#     """
#     h = holder(sql=sql, dialect=DIALECT, with_tables=True)
#
#     assert len(h.edges) == 5
#     for edge in h.edges:
#         assert edge.type == EdgeType.DIRECT
#     into_sum = [e for e in h.edges if e.child.name.lower() == "sum"]
#     assert len(into_sum) == 2
#     for edge in into_sum:
#         assert edge.subtype == EdgeSubtype.AGG
#     aggregated = [e for e in h.edges if e.subtype == EdgeSubtype.AGG]
#     transformed = [e for e in h.edges if e.subtype == EdgeSubtype.TRANSFORM]
#     assert len(aggregated) == 4
#     assert len(transformed) == 1
#     assert transformed[0].child.name.lower() != "sum"


@pytest.mark.parametrize(
    "sql, expected",
    [
        (
            "INSERT INTO fruit.processed (name) SELECT substring(name, 2) FROM fruit.raw;",
            [
                {
                    "source": "column[fruit.raw.name]",
                    "target": "function[SUBSTRING]",
                    "type": "DIRECT",
                    "subtype": "TRANSFORMATION",
                    "arg_index": 0,
                },
                {
                    "source": "function[SUBSTRING]",
                    "target": "column[fruit.processed.name]",
                    "type": "DIRECT",
                    "subtype": "IDENTITY",
                },
                {
                    "source": "literal[2]",
                    "target": "function[SUBSTRING]",
                    "type": "DIRECT",
                    "subtype": "TRANSFORMATION",
                    "arg_index": 1,
                },
            ],
        ),
        (
            "INSERT INTO fruit.processed (name) SELECT substring(name, 2, 4) FROM fruit.raw;",
            [
                {
                    "source": "column[fruit.raw.name]",
                    "target": "function[SUBSTRING]",
                    "type": "DIRECT",
                    "subtype": "TRANSFORMATION",
                    "arg_index": 0,
                },
                {
                    "source": "function[SUBSTRING]",
                    "target": "column[fruit.processed.name]",
                    "type": "DIRECT",
                    "subtype": "IDENTITY",
                },
                {
                    "source": "literal[2]",
                    "target": "function[SUBSTRING]",
                    "type": "DIRECT",
                    "subtype": "TRANSFORMATION",
                    "arg_index": 1,
                },
                {
                    "source": "literal[4]",
                    "target": "function[SUBSTRING]",
                    "type": "DIRECT",
                    "subtype": "TRANSFORMATION",
                    "arg_index": 2,
                },
            ],
        ),
        (
            "INSERT INTO fruit.processed (name) SELECT substring(name FROM 2) FROM fruit.raw;",
            [
                {
                    "source": "column[fruit.raw.name]",
                    "target": "function[SUBSTRING]",
                    "type": "DIRECT",
                    "subtype": "TRANSFORMATION",
                    "arg_index": 0,
                },
                {
                    "source": "function[SUBSTRING]",
                    "target": "column[fruit.processed.name]",
                    "type": "DIRECT",
                    "subtype": "IDENTITY",
                },
                {
                    "source": "literal[2]",
                    "target": "function[SUBSTRING]",
                    "type": "DIRECT",
                    "subtype": "TRANSFORMATION",
                    "arg_index": 1,
                },
            ],
        ),
        (
            "INSERT INTO fruit.processed (name) SELECT substring(name FROM 2 FOR 4) FROM fruit.raw;",
            [
                {
                    "source": "column[fruit.raw.name]",
                    "target": "function[SUBSTRING]",
                    "type": "DIRECT",
                    "subtype": "TRANSFORMATION",
                    "arg_index": 0,
                },
                {
                    "source": "function[SUBSTRING]",
                    "target": "column[fruit.processed.name]",
                    "type": "DIRECT",
                    "subtype": "IDENTITY",
                },
                {
                    "source": "literal[2]",
                    "target": "function[SUBSTRING]",
                    "type": "DIRECT",
                    "subtype": "TRANSFORMATION",
                    "arg_index": 1,
                },
                {
                    "source": "literal[4]",
                    "target": "function[SUBSTRING]",
                    "type": "DIRECT",
                    "subtype": "TRANSFORMATION",
                    "arg_index": 2,
                },
            ],
        ),
    ],
)
def test__substring_function_edges_are_tagged_as_transformation(holder, sql, expected):
    h = holder(sql=sql, dialect=DIALECT, with_tables=True)

    structure = edge_structure(h)
    assert structure == expected
