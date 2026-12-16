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
    return structure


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
            "type": "direct",
            "subtype": "transform",
            "arg_index": 0,
        },
        {
            "source": "column[fruit.raw.name]",
            "target": "column[fruit.processed.name]",
            "type": "direct",
            "subtype": "identity",
        },
        {
            "source": "function[UPPER]",
            "target": "column[fruit.processed.kind]",
            "type": "direct",
            "subtype": "identity",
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
            "type": "direct",
            "subtype": "identity",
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
            "type": "direct",
            "subtype": "transform",
            "arg_index": 0,
        },
        {
            "source": "function[UPPER]",
            "target": "column[fruit.processed.name]",
            "type": "direct",
            "subtype": "identity",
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
            "type": "direct",
            "subtype": "aggregate",
            "arg_index": 0,
        },
        {
            "source": "function[SUM]",
            "target": "column[fruit.processed.amount]",
            "type": "direct",
            "subtype": "identity",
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
            "source": "literal[1]",
            "target": "function[SUM]",
            "type": "direct",
            "subtype": "aggregate",
            "arg_index": 0,
        },
        {
            "source": "function[SUM]",
            "target": "column[fruit.processed.amount]",
            "type": "direct",
            "subtype": "identity",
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
            "type": "direct",
            "subtype": "aggregate",
            "arg_index": 0,
        },
        {
            "source": "function[SUM]",
            "target": "function[ADD]",
            "type": "direct",
            "subtype": "transform",
            "arg_index": 0,
        },
        {
            "source": "literal[1]",
            "target": "function[SUM]",
            "type": "direct",
            "subtype": "aggregate",
            "arg_index": 0,
        },
        {
            "source": "function[SUM]",
            "target": "function[ADD]",
            "type": "direct",
            "subtype": "transform",
            "arg_index": 1,
        },
        {
            "source": "function[ADD]",
            "target": "column[fruit.processed.amount]",
            "type": "direct",
            "subtype": "identity",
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
            "type": "direct",
            "subtype": "transform",
            "arg_index": 0,
        },
        {
            "source": "literal[2]",
            "target": "function[SUBSTRING]",
            "type": "direct",
            "subtype": "control",
            "arg_index": 1,
        },
        {
            "source": "function[SUBSTRING]",
            "target": "column[fruit.processed.name]",
            "type": "direct",
            "subtype": "identity",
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
            "type": "direct",
            "subtype": "identity",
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
            "type": "direct",
            "subtype": "transform",
            "arg_index": 0,
        },
        {
            "source": "function[UPPER]",
            "target": "column[fruit.processed.name]",
            "type": "direct",
            "subtype": "identity",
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
            "type": "direct",
            "subtype": "transform",
            "arg_index": 0,
        },
        {
            "source": 'interval["1 DAY"]',
            "target": "function[ADD]",
            "type": "direct",
            "subtype": "transform",
            "arg_index": 1,
        },
        {
            "source": "function[ADD]",
            "target": "column[fruit.processed.created_at]",
            "type": "direct",
            "subtype": "identity",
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
            "type": "direct",
            "subtype": "identity",
        },
        {
            "source": "jsonpath[.a]",
            "target": "column[fruit.processed.name]",
            "type": "direct",
            "subtype": "identity",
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
            "type": "direct",
            "subtype": "identity",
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
            "type": "direct",
            "subtype": "identity",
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
            "type": "direct",
            "subtype": "unknown",
            "arg_index": 0,
        },
        {
            "source": "column[source.amount]",
            "target": "column[_0.amount]",
            "type": "direct",
            "subtype": "identity",
        },
        {
            "source": "function[SUM]",
            "target": "pivot[]",
            "type": "direct",
            "subtype": "aggregate",
        },
        {
            "source": "pivot[]",
            "target": "column[target.john_total]",
            "type": "direct",
            "subtype": "identity",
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
            "type": "direct",
            "subtype": "identity",
        },
        {
            "source": 'literal["john"]',
            "target": "unpivot[]",
            "type": "direct",
            "subtype": "identity",
        },
        {
            "source": "unpivot[]",
            "target": "column[target.amount]",
            "type": "direct",
            "subtype": "identity",
        },
        {
            "source": "unpivot[]",
            "target": "column[target.name]",
            "type": "direct",
            "subtype": "identity",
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
            "type": "direct",
            "subtype": "identity",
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
            "type": "direct",
            "subtype": "identity",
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
            "source": "array[]",
            "target": "function[UNNEST]",
            "type": "direct",
            "subtype": "transform",
            "arg_index": 0,
        },
        {
            "source": "literal[1]",
            "target": "array[]",
            "type": "direct",
            "subtype": "unknown",
            "arg_index": 0,
        },
        {
            "source": "literal[2]",
            "target": "array[]",
            "type": "direct",
            "subtype": "unknown",
            "arg_index": 1,
        },
        {
            "source": "column[x.n]",
            "target": "column[public.tgt.n]",
            "type": "direct",
            "subtype": "identity",
        },
        {
            "source": "column[x.v]",
            "target": "column[public.tgt.v]",
            "type": "direct",
            "subtype": "identity",
        },
        {
            "source": "function[UNNEST]",
            "target": "column[x.v]",
            "type": "direct",
            "subtype": "identity",
        },
        {
            "source": "series[]",
            "target": "column[x.n]",
            "type": "direct",
            "subtype": "identity",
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
            "source": "star[*]",
            "target": "function[COUNT]",
            "type": "direct",
            "subtype": "aggregate",
            "arg_index": 0,
        },
        {
            "source": "function[COUNT]",
            "target": "column[fruit.processed.number]",
            "type": "direct",
            "subtype": "identity",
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
            "type": "direct",
            "subtype": "identity",
        },
    ]


def test__substring_three_argument_edges(holder):
    sql = """
    INSERT INTO fruit.processed (name) SELECT substring(name, 2, 3) FROM fruit.raw;
    """
    h = holder(sql=sql, dialect=DIALECT, with_tables=True)

    structure = edge_structure(h)
    assert structure == [
        {
            "source": "column[fruit.raw.name]",
            "target": "function[SUBSTRING]",
            "type": "direct",
            "subtype": "transform",
            "arg_index": 0,
        },
        {
            "source": "literal[2]",
            "target": "function[SUBSTRING]",
            "type": "direct",
            "subtype": "control",
            "arg_index": 1,
        },
        {
            "source": "literal[3]",
            "target": "function[SUBSTRING]",
            "type": "direct",
            "subtype": "control",
            "arg_index": 2,
        },
        {
            "source": "function[SUBSTRING]",
            "target": "column[fruit.processed.name]",
            "type": "direct",
            "subtype": "identity",
        },
    ]


def test__column_in_control_position_edge(holder):
    sql = """
    CREATE TABLE src(a TEXT, b INT);
    CREATE TABLE tgt(s TEXT);
    INSERT INTO tgt SELECT substring(a, b, 1) FROM src;
    """
    h = holder(sql=sql, dialect=DIALECT)

    structure = edge_structure(h)
    assert structure == [
        {
            "source": "column[public.src.a]",
            "target": "function[SUBSTRING]",
            "type": "direct",
            "subtype": "transform",
            "arg_index": 0,
        },
        {
            "source": "column[public.src.b]",
            "target": "function[SUBSTRING]",
            "type": "direct",
            "subtype": "control",
            "arg_index": 1,
        },
        {
            "source": "literal[1]",
            "target": "function[SUBSTRING]",
            "type": "direct",
            "subtype": "control",
            "arg_index": 2,
        },
        {
            "source": "function[SUBSTRING]",
            "target": "column[public.tgt.s]",
            "type": "direct",
            "subtype": "identity",
        },
    ]


def test__to_char_format_edges(holder):
    sql = """
    CREATE TABLE src(d DATE);
    CREATE TABLE tgt(s TEXT);
    INSERT INTO tgt SELECT to_char(d, 'YYYY') FROM src;
    """
    h = holder(sql=sql, dialect=DIALECT)

    structure = edge_structure(h)
    assert structure == [
        {
            "source": "column[public.src.d]",
            "target": "function[TO_CHAR]",
            "type": "direct",
            "subtype": "transform",
            "arg_index": 0,
        },
        {
            "source": 'literal["%Y"]',
            "target": "function[TO_CHAR]",
            "type": "direct",
            "subtype": "control",
            "arg_index": 1,
        },
        {
            "source": "function[TO_CHAR]",
            "target": "column[public.tgt.s]",
            "type": "direct",
            "subtype": "identity",
        },
    ]


def test__round_digits_edges(holder):
    sql = """
    CREATE TABLE src(a NUMERIC);
    CREATE TABLE tgt(r NUMERIC);
    INSERT INTO tgt SELECT round(a, 2) FROM src;
    """
    h = holder(sql=sql, dialect=DIALECT)

    structure = edge_structure(h)
    assert structure == [
        {
            "source": "column[public.src.a]",
            "target": "function[ROUND]",
            "type": "direct",
            "subtype": "transform",
            "arg_index": 0,
        },
        {
            "source": "literal[2]",
            "target": "function[ROUND]",
            "type": "direct",
            "subtype": "control",
            "arg_index": 1,
        },
        {
            "source": "function[ROUND]",
            "target": "column[public.tgt.r]",
            "type": "direct",
            "subtype": "identity",
        },
    ]


def test__replace_search_and_replacement_edges(holder):
    sql = """
    CREATE TABLE src(a TEXT);
    CREATE TABLE tgt(s TEXT);
    INSERT INTO tgt SELECT replace(a, 'x', 'y') FROM src;
    """
    h = holder(sql=sql, dialect=DIALECT)

    structure = edge_structure(h)
    assert structure == [
        {
            "source": "column[public.src.a]",
            "target": "function[REPLACE]",
            "type": "direct",
            "subtype": "transform",
            "arg_index": 0,
        },
        {
            "source": 'literal["x"]',
            "target": "function[REPLACE]",
            "type": "direct",
            "subtype": "control",
            "arg_index": 1,
        },
        {
            "source": 'literal["y"]',
            "target": "function[REPLACE]",
            "type": "direct",
            "subtype": "transform",
            "arg_index": 2,
        },
        {
            "source": "function[REPLACE]",
            "target": "column[public.tgt.s]",
            "type": "direct",
            "subtype": "identity",
        },
    ]


def test__coalesce_arguments_are_transformation(holder):
    sql = """
    CREATE TABLE src(a INT, b INT);
    CREATE TABLE tgt(v INT);
    INSERT INTO tgt SELECT coalesce(a, b) FROM src;
    """
    h = holder(sql=sql, dialect=DIALECT)

    structure = edge_structure(h)
    assert structure == [
        {
            "source": "column[public.src.a]",
            "target": "function[COALESCE]",
            "type": "direct",
            "subtype": "transform",
            "arg_index": 0,
        },
        {
            "source": "column[public.src.b]",
            "target": "function[COALESCE]",
            "type": "direct",
            "subtype": "transform",
            "arg_index": 1,
        },
        {
            "source": "function[COALESCE]",
            "target": "column[public.tgt.v]",
            "type": "direct",
            "subtype": "identity",
        },
    ]


def test__greatest_arguments_are_transformation(holder):
    sql = """
    CREATE TABLE src(a INT, b INT);
    CREATE TABLE tgt(v INT);
    INSERT INTO tgt SELECT greatest(a, b) FROM src;
    """
    h = holder(sql=sql, dialect=DIALECT)

    structure = edge_structure(h)
    assert structure == [
        {
            "source": "column[public.src.a]",
            "target": "function[GREATEST]",
            "type": "direct",
            "subtype": "transform",
            "arg_index": 0,
        },
        {
            "source": "column[public.src.b]",
            "target": "function[GREATEST]",
            "type": "direct",
            "subtype": "transform",
            "arg_index": 1,
        },
        {
            "source": "function[GREATEST]",
            "target": "column[public.tgt.v]",
            "type": "direct",
            "subtype": "identity",
        },
    ]


def test__length_argument_is_transformation(holder):
    sql = """
    CREATE TABLE src(a TEXT);
    CREATE TABLE tgt(n INT);
    INSERT INTO tgt SELECT length(a) FROM src;
    """
    h = holder(sql=sql, dialect=DIALECT)

    structure = edge_structure(h)
    assert structure == [
        {
            "source": "column[public.src.a]",
            "target": "function[LENGTH]",
            "type": "direct",
            "subtype": "transform",
            "arg_index": 0,
        },
        {
            "source": "function[LENGTH]",
            "target": "column[public.tgt.n]",
            "type": "direct",
            "subtype": "identity",
        },
    ]


def test__strpos_arguments_are_transformation(holder):
    sql = """
    CREATE TABLE src(a TEXT);
    CREATE TABLE tgt(p INT);
    INSERT INTO tgt SELECT strpos(a, 'b') FROM src;
    """
    h = holder(sql=sql, dialect=DIALECT)

    structure = edge_structure(h)
    assert structure == [
        {
            "source": "column[public.src.a]",
            "target": "function[POSITION]",
            "type": "direct",
            "subtype": "transform",
            "arg_index": 0,
        },
        {
            "source": 'literal["b"]',
            "target": "function[POSITION]",
            "type": "direct",
            "subtype": "transform",
            "arg_index": 1,
        },
        {
            "source": "function[POSITION]",
            "target": "column[public.tgt.p]",
            "type": "direct",
            "subtype": "identity",
        },
    ]


def test__concat_ws_separator_and_arguments_are_transformation(holder):
    sql = """
    CREATE TABLE src(a TEXT, b TEXT);
    CREATE TABLE tgt(s TEXT);
    INSERT INTO tgt SELECT concat_ws(',', a, b) FROM src;
    """
    h = holder(sql=sql, dialect=DIALECT)

    structure = edge_structure(h)
    assert structure == [
        {
            "source": 'literal[","]',
            "target": "function[CONCAT_WS]",
            "type": "direct",
            "subtype": "transform",
            "arg_index": 0,
        },
        {
            "source": "column[public.src.a]",
            "target": "function[CONCAT_WS]",
            "type": "direct",
            "subtype": "transform",
            "arg_index": 1,
        },
        {
            "source": "column[public.src.b]",
            "target": "function[CONCAT_WS]",
            "type": "direct",
            "subtype": "transform",
            "arg_index": 2,
        },
        {
            "source": "function[CONCAT_WS]",
            "target": "column[public.tgt.s]",
            "type": "direct",
            "subtype": "identity",
        },
    ]


def test__sum_argument_is_aggregation(holder):
    sql = """
    CREATE TABLE src(a INT);
    CREATE TABLE tgt(s INT);
    INSERT INTO tgt SELECT sum(a) FROM src;
    """
    h = holder(sql=sql, dialect=DIALECT)

    structure = edge_structure(h)
    assert structure == [
        {
            "source": "column[public.src.a]",
            "target": "function[SUM]",
            "type": "direct",
            "subtype": "aggregate",
            "arg_index": 0,
        },
        {
            "source": "function[SUM]",
            "target": "column[public.tgt.s]",
            "type": "direct",
            "subtype": "identity",
        },
    ]


def test__cast_type_argument_is_not_an_edge(holder):
    sql = """
    CREATE TABLE src(a TEXT);
    CREATE TABLE tgt(n INT);
    INSERT INTO tgt SELECT CAST(a AS INT) FROM src;
    """
    h = holder(sql=sql, dialect=DIALECT)

    structure = edge_structure(h)
    assert structure == [
        {
            "source": "column[public.src.a]",
            "target": "function[CAST]",
            "type": "direct",
            "subtype": "transform",
            "arg_index": 0,
        },
        {
            "source": "function[CAST]",
            "target": "column[public.tgt.n]",
            "type": "direct",
            "subtype": "identity",
        },
    ]
