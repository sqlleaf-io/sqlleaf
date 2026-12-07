
from tests.new_fixtures import holder as holder

DIALECT = "postgres"

# TODO: iterate over edges in order of their arg_index, if defined


def edge_structure(h) -> list[dict]:
    structure = []
    for e in h.edges:
        entry = {
            "source": e.parent.friendly_name,
            "target": e.child.friendly_name,
            "type": e.to_dict().get("type"),
            "subtype": e.to_dict().get("subtype"),
        }
        if e.arg_index is not None:
            entry["arg_index"] = e.arg_index
        structure.append(entry)
    return sorted(structure, key=lambda d: (d["source"], d["target"]))


def test__edge_to_dict(holder):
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


def test__column_to_column_edge(holder):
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


def test__function_edges(holder):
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


def test__aggregation_function_argument_edge(holder):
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


def test__aggregation_function_literal_argument_edge(holder):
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


def test__repeated_aggregation_function_edges(holder):
    sql = """
    INSERT INTO fruit.processed (amount) SELECT sum(age) + sum(1) FROM fruit.raw;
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
            "source": "function[ADD]",
            "target": "column[fruit.processed.amount]",
            "type": "DIRECT",
            "subtype": "IDENTITY",
        },
        {
            "source": "function[SUM]",
            "target": "function[ADD]",
            "type": "DIRECT",
            "subtype": "TRANSFORMATION",
            "arg_index": 0,
        },
        {
            "source": "function[SUM]",
            "target": "function[ADD]",
            "type": "DIRECT",
            "subtype": "TRANSFORMATION",
            "arg_index": 1,
        },
        {
            "source": "literal[1]",
            "target": "function[SUM]",
            "type": "DIRECT",
            "subtype": "TRANSFORMATION",
            "arg_index": 1,
        },
    ]


def test__substring_function_edges(holder):
    sql = """
    INSERT INTO fruit.processed (name) SELECT substring(name, 2) FROM fruit.raw;
    """
    h = holder(sql=sql, dialect=DIALECT, with_tables=True)

    structure = edge_structure(h)
    assert structure == [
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
    ]


def test__column_node_kind(holder):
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


def test__function_node_kind(holder):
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


def test__interval_node_kind(holder):
    sql = """
    INSERT INTO fruit.processed (created_at) SELECT created_at + INTERVAL '1 day' FROM fruit.processed;
    """
    h = holder(sql=sql, dialect=DIALECT, with_tables=True)

    structure = edge_structure(h)

    assert structure == [
        {
            "source": "column[fruit.processed.created_at]",
            "target": "function[ADD]",
            "type": "DIRECT",
            "subtype": "TRANSFORMATION",
            "arg_index": 0,
        },
        {
            "source": "function[ADD]",
            "target": "column[fruit.processed.created_at]",
            "type": "DIRECT",
            "subtype": "IDENTITY",
        },
        {
            "source": 'interval["1 DAY"]',
            "target": "function[ADD]",
            "type": "DIRECT",
            "subtype": "TRANSFORMATION",
            "arg_index": 1,
        },
    ]


def test__jsonpath_node_kind(holder):
    sql = """
    INSERT INTO fruit.processed (name) SELECT jsonblob->>'a' FROM fruit.raw;
    """
    h = holder(sql=sql, dialect=DIALECT, with_tables=True)

    structure = edge_structure(h)

    assert structure == [
        {
            "source": "column[fruit.raw.jsonblob]",
            "target": "jsonpath[.a]",
            "type": "DIRECT",
            "subtype": "IDENTITY",
        },
        {
            "source": "jsonpath[.a]",
            "target": "column[fruit.processed.name]",
            "type": "DIRECT",
            "subtype": "IDENTITY",
        },
    ]


def test__literal_node_kind(holder):
    sql = """
    INSERT INTO fruit.processed (name) SELECT 'abc' FROM fruit.raw;
    """
    h = holder(sql=sql, dialect=DIALECT, with_tables=True)

    structure = edge_structure(h)

    assert structure == [
        {
            "source": 'literal["abc"]',
            "target": "column[fruit.processed.name]",
            "type": "DIRECT",
            "subtype": "IDENTITY",
        },
    ]


def test__null_node_kind(holder):
    sql = """
    INSERT INTO fruit.processed (name) SELECT NULL FROM fruit.raw;
    """
    h = holder(sql=sql, dialect=DIALECT, with_tables=True)

    structure = edge_structure(h)

    assert structure == [
        {
            "source": "null[NULL]",
            "target": "column[fruit.processed.name]",
            "type": "DIRECT",
            "subtype": "IDENTITY",
        },
    ]


def test__pivot_node_kind(holder):
    sql = """
    CREATE TABLE source(name VARCHAR, amount INT);
    CREATE TABLE target(john_total INT);

    INSERT INTO target
    SELECT * FROM (SELECT name, amount FROM source) PIVOT (SUM(amount) FOR name IN ('john'));
    """
    h = holder(sql=sql, dialect="redshift")

    structure = edge_structure(h)

    assert structure == [
        {
            "source": "column[_0.amount]",
            "target": "function[SUM]",
            "type": None,
            "subtype": None,
            "arg_index": 0,
        },
        {
            "source": "column[source.amount]",
            "target": "column[_0.amount]",
            "type": "DIRECT",
            "subtype": "IDENTITY",
        },
        {
            "source": "function[SUM]",
            "target": "pivot[]",
            "type": "DIRECT",
            "subtype": "AGGREGATION",
        },
        {
            "source": "pivot[]",
            "target": "column[target.john_total]",
            "type": "DIRECT",
            "subtype": "IDENTITY",
        },
    ]


def test__unpivot_node_kind(holder):
    sql = """
    CREATE TABLE source(john_total INT);
    CREATE TABLE target(name VARCHAR, amount INT);

    INSERT INTO target
    SELECT name, amount FROM source UNPIVOT (amount FOR name IN (john_total AS 'john'));
    """
    h = holder(sql=sql, dialect="redshift")

    structure = edge_structure(h)

    assert structure == [
        {
            "source": "column[source.john_total]",
            "target": "unpivot[]",
            "type": "DIRECT",
            "subtype": "IDENTITY",
        },
        {
            "source": 'literal["john"]',
            "target": "unpivot[]",
            "type": "DIRECT",
            "subtype": "IDENTITY",
        },
        {
            "source": "unpivot[]",
            "target": "column[target.amount]",
            "type": "DIRECT",
            "subtype": "IDENTITY",
        },
        {
            "source": "unpivot[]",
            "target": "column[target.name]",
            "type": "DIRECT",
            "subtype": "IDENTITY",
        },
    ]


def test__program_node_kind(holder):
    sql = """
    CREATE TABLE tgt(a TEXT);
    COPY tgt FROM PROGRAM 'echo hi';
    """
    h = holder(sql=sql, dialect=DIALECT)

    structure = edge_structure(h)

    assert structure == [
        {
            "source": "program[echo]",
            "target": "column[public.tgt.a]",
            "type": "DIRECT",
            "subtype": "IDENTITY",
        },
    ]


def test__sequence_node_kind(holder):
    sql = """
    CREATE SEQUENCE seq START 1;
    INSERT INTO fruit.processed (number) SELECT nextval('seq') FROM fruit.raw;
    """
    h = holder(sql=sql, dialect=DIALECT, with_tables=True)

    structure = edge_structure(h)

    assert structure == [
        {
            "source": "sequence[seq]",
            "target": "column[fruit.processed.number]",
            "type": "DIRECT",
            "subtype": "IDENTITY",
        },
    ]


def test__series_node_kind(holder):
    sql = """
    CREATE TABLE tgt(v INT, n INT);
    INSERT INTO tgt SELECT x.v, x.n FROM unnest(ARRAY[1,2]) WITH ORDINALITY AS x(v, n);
    """
    h = holder(sql=sql, dialect=DIALECT)

    structure = edge_structure(h)

    assert structure == [
        {
            "source": "column[x.n]",
            "target": "column[public.tgt.n]",
            "type": "DIRECT",
            "subtype": "IDENTITY",
        },
        {
            "source": "column[x.v]",
            "target": "column[public.tgt.v]",
            "type": "DIRECT",
            "subtype": "IDENTITY",
        },
        {
            "source": "function[UNNEST]",
            "target": "column[x.v]",
            "type": "DIRECT",
            "subtype": "IDENTITY",
        },
        {
            "source": "literal[{1,2}]",
            "target": "function[UNNEST]",
            "type": "DIRECT",
            "subtype": "TRANSFORMATION",
            "arg_index": 0,
        },
        {
            "source": "series[]",
            "target": "column[x.n]",
            "type": "DIRECT",
            "subtype": "IDENTITY",
        },
    ]


def test__star_node_kind(holder):
    sql = """
    INSERT INTO fruit.processed (number) SELECT count(*) FROM fruit.raw;
    """
    h = holder(sql=sql, dialect=DIALECT, with_tables=True)

    structure = edge_structure(h)

    assert structure == [
        {
            "source": "function[COUNT]",
            "target": "column[fruit.processed.number]",
            "type": "DIRECT",
            "subtype": "IDENTITY",
        },
        {
            "source": "star[*]",
            "target": "function[COUNT]",
            "type": "DIRECT",
            "subtype": "AGGREGATION",
            "arg_index": 0,
        },
    ]


def test__window_node_kind(holder):
    sql = """
    INSERT INTO fruit.processed (number) SELECT row_number() OVER (PARTITION BY name ORDER BY age) FROM fruit.raw;
    """
    h = holder(sql=sql, dialect=DIALECT, with_tables=True)

    structure = edge_structure(h)

    assert structure == [
        {
            "source": "window[ROW_NUMBER]",
            "target": "column[fruit.processed.number]",
            "type": "DIRECT",
            "subtype": "IDENTITY",
        },
    ]
