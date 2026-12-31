import os
import sys

import pytest

from tests.new_fixtures import holder as holder

sys.path.append(os.path.join(os.path.dirname(__file__), "..", "..", ".."))

from sqlleaf.models.query import TableQuery, UpdateQuery

DIALECT = "postgres"


def test__update_self_join(holder):
    sql = """
    UPDATE fruit.processed t
    SET age = t2.age
    FROM fruit.processed AS t2
    WHERE t.name = t2.name;
    """
    h = holder(sql=sql, dialect=DIALECT, with_tables=True)

    assert h.paths == [
        ["column[fruit.processed.age]", "column[fruit.processed.age]"],
    ]
    assert h.nodes_full == ["column[name=age type=INT properties=[kind=table table=processed schema=fruit]]"]
    assert len(h.edges) == 1
    assert [UpdateQuery] == h.query_types


def test__update_values(holder):
    sql = """
    UPDATE fruit.processed p
    SET (name, age) = (VALUES('apple', 10));
    """
    h = holder(sql=sql, dialect=DIALECT, with_tables=True)

    assert (
        h.holders[0].transformed.statement.sql(dialect=DIALECT)
        == "INSERT INTO fruit.processed AS p (name, age) SELECT 'apple' AS name, 10 AS age FROM fruit.processed AS p"
    )
    assert h.paths == [
        ['literal["apple"]', "column[fruit.processed.name]"],
        ["literal[10]", "column[fruit.processed.age]"],
    ]
    assert len(h.nodes_full) == 4
    assert len(h.edges) == 2


def test__update_from_values(holder):
    sql = """
    UPDATE fruit.processed p
    SET name = v.new_name, age = v.new_age
    FROM (
        VALUES ('apple', 10), ('banana', 20)
    ) AS v(new_name, new_age);
    """
    h = holder(sql=sql, dialect=DIALECT, with_tables=True)

    assert (
        h.holders[0].transformed.statement.sql(dialect=DIALECT)
        == "INSERT INTO fruit.processed AS p (name, age) SELECT v.new_name AS name, v.new_age AS age FROM (SELECT 'apple' AS new_name, 10 AS new_age UNION ALL SELECT 'banana' AS new_name, 20 AS new_age) AS v"
    )

    assert h.paths == [
        ['literal["apple"]', "column[v.new_name]", "column[fruit.processed.name]"],
        ['literal["banana"]', "column[v.new_name]", "column[fruit.processed.name]"],
        ["literal[10]", "column[v.new_age]", "column[fruit.processed.age]"],
        ["literal[20]", "column[v.new_age]", "column[fruit.processed.age]"],
    ]
    assert (
        "column[name=new_age type=INT properties=[kind=derived_table table=v] position=[statement=0]]" in h.nodes_full
    )
    assert (
        "column[name=new_name type=VARCHAR properties=[kind=derived_table table=v] position=[statement=0]]"
        in h.nodes_full
    )
    assert len(h.nodes_full) == 8
    assert len(h.edges) == 6


def test__update_from_values_joined_to_table(holder):
    sql = """
    CREATE TABLE target (x INT);
    CREATE TABLE source (id INT);

    UPDATE target t
    SET x = v.a
    FROM (VALUES (1)) AS v(a)
    JOIN source s ON TRUE;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.holders[-1].transformed.statement.sql(dialect=DIALECT) == (
        "INSERT INTO public.target AS t (x) SELECT v.a AS x FROM (SELECT 1 AS a) AS v CROSS JOIN public.source AS s"
    )
    assert h.paths == [["literal[1]", "column[v.a]", "column[public.target.x]"]]


def test__update_inheritance_only(holder):
    sql = """
    CREATE TABLE fruit.parent (price NUMERIC);
    CREATE TABLE fruit.child () INHERITS (fruit.parent);

    UPDATE ONLY fruit.parent
    SET price = 10;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.paths == [["literal[10]", "column[fruit.parent.price]"]]


def test__update_with_default(holder):
    sql = """
    CREATE TABLE source(age INT DEFAULT 3);

    UPDATE source
    SET age = DEFAULT;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.paths == [
        ["literal[3]", "column[public.source.age]"],
    ]
    assert len(h.nodes_full) == 2
    assert len(h.edges) == 1


def test__update_simple(holder):
    sql = """
    UPDATE fruit.processed p
    SET name = 'john', age = r.age
    FROM fruit.raw r;
    """
    h = holder(sql=sql, dialect=DIALECT, with_tables=True)

    assert h.paths == [
        ['literal["john"]', "column[fruit.processed.name]"],
        ["column[fruit.raw.age]", "column[fruit.processed.age]"],
    ]
    assert [UpdateQuery] == h.query_types
    assert len(h.nodes) == 4
    assert len(h.edges) == 2


def test__update_with_subquery(holder):
    sql = """
    UPDATE fruit.processed
    SET amount = (
        SELECT COUNT(kind)
        FROM fruit.raw
    ), age = 5;
    """
    h = holder(sql=sql, dialect=DIALECT, with_tables=True)

    assert h.paths == [
        ["literal[5]", "column[fruit.processed.age]"],
        ["column[fruit.raw.kind]", "function[COUNT]", "column[fruit.processed.amount]"],
    ]
    assert len(h.nodes_full) == 5
    assert len(h.edges) == 3
    assert [UpdateQuery] == h.query_types


def test__update_with_join(holder):
    sql = """
    UPDATE fruit.processed p
    SET age = r.age
    FROM fruit.raw r
    WHERE p.name = r.name;
    """
    h = holder(sql=sql, dialect=DIALECT, with_tables=True)

    assert h.paths == [["column[fruit.raw.age]", "column[fruit.processed.age]"]]
    assert len(h.nodes_full) == 2
    assert len(h.edges) == 1
    assert [UpdateQuery] == h.query_types


def test__update_with_multiple_joins(holder):
    sql = """
    CREATE TABLE fruit.old (name VARCHAR);

    UPDATE fruit.processed p
    SET age = r.age
    FROM fruit.raw r
    JOIN fruit.old o
    ON r.name = o.name
    WHERE p.name = r.name;
    """
    h = holder(sql=sql, dialect=DIALECT, with_tables=True)

    assert h.paths == [["column[fruit.raw.age]", "column[fruit.processed.age]"]]
    assert len(h.nodes_full) == 2
    assert len(h.edges) == 1
    assert [TableQuery, UpdateQuery] == h.query_types


def test__update_with_case(holder):
    sql = """
    UPDATE fruit.processed
    SET name = CASE
        WHEN age > 50 THEN 'old'
        ELSE 'young'
    END;
    """
    h = holder(sql=sql, dialect=DIALECT, with_tables=True)

    assert h.paths == [
        ['literal["young"]', "column[fruit.processed.name]"],
        ['literal["old"]', "column[fruit.processed.name]"],
    ]
    assert len(h.nodes_full) == 3
    assert len(h.edges) == 2
    assert [UpdateQuery] == h.query_types


def test__update_with_function(holder):
    sql = """
    UPDATE fruit.processed
    SET name = LOWER(name);
    """
    h = holder(sql=sql, dialect=DIALECT, with_tables=True)

    assert h.paths == [
        ["column[fruit.processed.name]", "function[LOWER]", "column[fruit.processed.name]"],
    ]
    assert len(h.nodes_full) == 2
    assert len(h.edges) == 2
    assert [UpdateQuery] == h.query_types


def test__update_with_subquery_in_from(holder):
    sql = """
    UPDATE fruit.processed p
    SET age = s.max_age
    FROM (
        SELECT MAX(age) as max_age, kind
        FROM fruit.raw
        GROUP BY kind
    ) s
    WHERE p.kind = s.kind;
    """
    h = holder(sql=sql, dialect=DIALECT, with_tables=True)

    assert h.paths == [["column[fruit.raw.age]", "function[MAX]", "column[s.max_age]", "column[fruit.processed.age]"]]
    assert [UpdateQuery] == h.query_types


def test__update_multiple_columns(holder):
    sql = """
    UPDATE fruit.processed
    SET (name, age) = ('apple', 10);
    """
    h = holder(sql=sql, dialect=DIALECT, with_tables=True)

    assert h.paths == [
        ['literal["apple"]', "column[fruit.processed.name]"],
        ["literal[10]", "column[fruit.processed.age]"],
    ]
    assert (
        h.queries_transformed[0].statement.sql(dialect=DIALECT)
        == "INSERT INTO fruit.processed (name, age) SELECT 'apple' AS name, 10 AS age FROM fruit.processed AS processed"
    )


def test__update_multiple_columns_from_select(holder):
    sql = """
    UPDATE fruit.processed
    SET (name, age) = (SELECT UPPER(name), age FROM fruit.raw WHERE id = 1);
    """
    h = holder(sql=sql, dialect=DIALECT, with_tables=True)

    assert h.paths == [
        ["column[fruit.raw.name]", "function[UPPER]", "column[fruit.processed.name]"],
        ["column[fruit.raw.age]", "column[fruit.processed.age]"],
    ]
    assert h.nodes_full == [
        "function[name=UPPER type=VARCHAR position=[query_depth=0 query_width=0 statement=0 select=0]]",
        "column[name=age type=INT properties=[kind=table table=processed schema=fruit]]",
        "column[name=name type=VARCHAR properties=[kind=table table=processed schema=fruit]]",
        "column[name=age type=INT properties=[kind=table table=raw schema=fruit]]",
        "column[name=name type=VARCHAR properties=[kind=table table=raw schema=fruit]]",
    ]

    assert (
        h.queries_transformed[0].statement.sql(dialect=DIALECT)
        == "INSERT INTO fruit.processed (name, age) SELECT UPPER(raw.name) AS name, raw.age AS age FROM fruit.raw AS raw"
    )


def test__update_unqualified_target_column_with_from(holder):
    sql = """
    UPDATE fruit.processed p
    SET label = CONCAT(label, r.kind)
    FROM fruit.raw r
    WHERE p.name = r.name;
    """
    h = holder(sql=sql, dialect=DIALECT, with_tables=True)

    assert (
        h.holders[0].transformed.statement.sql(dialect=DIALECT)
        == "INSERT INTO fruit.processed AS p (label) SELECT CONCAT(p.label, r.kind) AS label FROM fruit.raw AS r CROSS JOIN fruit.processed AS p"
    )
    assert h.paths == [
        ["column[fruit.raw.kind]", "function[CONCAT]", "column[fruit.processed.label]", "function[CONCAT]"],
        ["column[fruit.processed.label]", "function[CONCAT]", "column[fruit.processed.label]"],
    ]
    assert [UpdateQuery] == h.query_types


def test__update_scalar_subquery_union_all(holder):
    sql = """
    UPDATE fruit.processed p
    SET label = (SELECT r.kind FROM fruit.raw r UNION ALL SELECT 'z' LIMIT 1)
    WHERE p.name = 'Ann';
    """
    h = holder(sql=sql, dialect=DIALECT, with_tables=True)

    assert h.paths == [
        ["column[fruit.raw.kind]", "column[fruit.processed.label]"],
        ['literal["z"]', "column[fruit.processed.label]"],
    ]


def test__update_single_column_tuple(holder):
    sql = "UPDATE fruit.raw SET (name) = (SELECT 'foo')"

    h = holder(sql=sql, dialect=DIALECT, with_tables=True)
    assert (
        h.holders[0].transformed.statement.sql(dialect=DIALECT)
        == "INSERT INTO fruit.raw (name) SELECT 'foo' AS name FROM fruit.raw AS raw"
    )

    assert h.paths == [['literal["foo"]', "column[fruit.raw.name]"]]
    assert h.nodes_full == [
        'literal[name="foo" type=VARCHAR position=[query_depth=0 query_width=0 statement=0 select=0]]',
        "column[name=name type=VARCHAR properties=[kind=table table=raw schema=fruit]]",
    ]


def test__update_scalar_subquery_lateral_references_target_alias(holder):
    sql = """
    UPDATE fruit.processed p
    SET label = (SELECT s.v FROM LATERAL (SELECT UPPER(p.name) AS v) s)
    """
    h = holder(sql=sql, dialect=DIALECT, with_tables=True)

    assert (
        h.holders[0].transformed.statement.sql(dialect=DIALECT)
        == "INSERT INTO fruit.processed AS p (label) SELECT (SELECT s.v AS v FROM LATERAL (SELECT UPPER(p.name) AS v) AS s) AS label FROM fruit.processed AS p"
    )
    assert h.paths == [
        ["column[fruit.processed.name]", "function[UPPER]", "column[s.v]", "column[fruit.processed.label]"]
    ]


def test__merge_using_values(holder):
    sql = """
    CREATE TABLE public.t (id int, name text, note text);
    MERGE INTO public.t USING (VALUES (1, 'a')) v(id, name) ON t.id = v.id
    WHEN MATCHED THEN UPDATE SET name = v.name;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.holders[-1].downstream_holders[0].transformed.statement.sql(dialect=DIALECT) == (
        "INSERT INTO public.t (name) SELECT v.name AS name FROM (SELECT 'a' AS name) AS v"
    )
    assert h.paths == [['literal["a"]', "column[v.name]", "column[public.t.name]"]]
    assert len(h.nodes) == 3
    assert len(h.edges) == 2


def test__merge_update_set_tuple_with_default(holder):
    sql = """
    CREATE TABLE public.t (id int, name text, note text default 'dflt');
    CREATE TABLE public.s (id int, name text, note text);
    MERGE INTO public.t USING public.s ON t.id = s.id
    WHEN MATCHED THEN UPDATE SET (name, note) = (s.name, DEFAULT);
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.holders[-1].downstream_holders[0].transformed.statement.sql(dialect=DIALECT) == (
        "INSERT INTO public.t (name, note) SELECT s.name AS name, 'dflt' AS note FROM public.s AS s"
    )
    assert h.paths == [["column[public.s.name]", "column[public.t.name]"], ['literal["dflt"]', "column[public.t.note]"]]
    assert len(h.nodes) == 4
    assert len(h.edges) == 2


def test__update_set_tuple_with_default(holder):
    sql = """
    CREATE TABLE public.t (id int, name text, note text default 'dflt');
    CREATE TABLE public.s (id int, name text, note text);
    UPDATE public.t SET (name, note) = (s.name, DEFAULT) FROM public.s WHERE t.id = s.id;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.holders[-1].transformed.statement.sql(dialect=DIALECT) == (
        "INSERT INTO public.t (name, note) SELECT s.name AS name, 'dflt' AS note FROM public.s AS s"
    )
    assert h.paths == [["column[public.s.name]", "column[public.t.name]"], ['literal["dflt"]', "column[public.t.note]"]]
    assert len(h.nodes) == 4
    assert len(h.edges) == 2


def test__update_subquery_unnest_array(holder):
    sql = """
    CREATE TABLE target (id INT, last_name TEXT);
    UPDATE target SET last_name = (SELECT x FROM unnest(ARRAY['q']) AS x);
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.paths == [
        ['literal["q"]', "array[]", "function[UNNEST]", "column[x.x]", "column[public.target.last_name]"],
    ]


@pytest.mark.parametrize(
    "function, alias",
    [("regexp_split_to_table", "s"), ("string_to_table", "v")],
)
def test__update_subquery_scalar_table_function(holder, function, alias):
    sql = f"""
    CREATE TABLE target (id INT, first_name TEXT, last_name TEXT);
    UPDATE target t SET last_name = (SELECT {alias} FROM {function}(t.first_name, ',') AS {alias} LIMIT 1);
    """
    h = holder(sql=sql, dialect=DIALECT)

    name = function.upper()
    assert h.paths == [
        [
            "column[public.target.first_name]",
            f"function[{name}]",
            f"column[{alias}.{alias}]",
            "column[public.target.last_name]",
        ],
        ['literal[","]', f"function[{name}]", f"column[{alias}.{alias}]", "column[public.target.last_name]"],
    ]
