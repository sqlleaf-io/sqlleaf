import os
import sys

import pytest

from tests.new_fixtures import holder as holder

sys.path.append(os.path.join(os.path.dirname(__file__), "..", "..", ".."))

DIALECT = "postgres"

WHOLE_ROW_ARGUMENT_SQL = """
    CREATE TABLE items (a INT, b TEXT);
    CREATE TABLE dest (result TEXT);
    INSERT INTO dest SELECT {expression} FROM items q {join} items p ON {condition};
"""

COMPOSITE_STAR_SQL = """
    CREATE TABLE items (a INT, b TEXT);
    CREATE TABLE dest (a INT, b TEXT);
    INSERT INTO dest {query};
"""


def test__star_expression_on_correlated_subquery(holder):
    sql = COMPOSITE_STAR_SQL.format(query="SELECT (SELECT q FROM items q WHERE q.a = p.a LIMIT 1).* FROM items p")
    h = holder(sql=sql, dialect=DIALECT)

    assert h.holders[-1].transformed.statement.sql(dialect=DIALECT) == (
        "INSERT INTO public.dest (a, b) "
        "SELECT (SELECT q AS q FROM public.items AS q WHERE p.a = q.a LIMIT 1).a AS a, "
        "(SELECT q AS q FROM public.items AS q WHERE p.a = q.a LIMIT 1).b AS b FROM public.items AS p"
    )
    assert h.paths == [
        ["column[public.items.a]", "column[public.dest.a]"],
        ["column[public.items.b]", "column[public.dest.b]"],
    ]


def test__star_expression_on_nested_scalar_subquery(holder):
    h = holder(
        sql=COMPOSITE_STAR_SQL.format(query="SELECT ((SELECT (SELECT p FROM items p LIMIT 1))).*"), dialect=DIALECT
    )

    assert h.holders[-1].transformed.statement.sql(dialect=DIALECT) == (
        "INSERT INTO public.dest (a, b) SELECT (SELECT p AS p FROM public.items AS p LIMIT 1).a AS a, "
        "(SELECT p AS p FROM public.items AS p LIMIT 1).b AS b"
    )
    assert h.paths == [
        ["column[public.items.a]", "column[public.dest.a]"],
        ["column[public.items.b]", "column[public.dest.b]"],
    ]


def test__star_expression_on_cte_whole_row_column(holder):
    h = holder(
        sql=COMPOSITE_STAR_SQL.format(query="WITH c AS (SELECT p FROM items p) SELECT (c.p).* FROM c"), dialect=DIALECT
    )

    assert h.holders[-1].transformed.statement.sql(dialect=DIALECT) == (
        "INSERT INTO public.dest (a, b) WITH c AS (SELECT p AS p FROM public.items AS p) "
        "SELECT (c.p).a AS a, (c.p).b AS b FROM c AS c"
    )
    assert h.paths == [
        ["column[public.items.*]", "column[c.p]", "column[public.dest.a]"],
        ["column[public.items.*]", "column[c.p]", "column[public.dest.b]"],
    ]


def test__star_expression_on_window_result(holder):
    h = holder(sql=COMPOSITE_STAR_SQL.format(query="SELECT (FIRST_VALUE(p) OVER ()).* FROM items p"), dialect=DIALECT)

    assert h.holders[-1].transformed.statement.sql(dialect=DIALECT) == (
        "INSERT INTO public.dest (a, b) SELECT (FIRST_VALUE(p) OVER ()).a AS a, "
        "(FIRST_VALUE(p) OVER ()).b AS b FROM public.items AS p"
    )
    assert h.paths == [
        ["column[public.items.a]", "window[FIRST_VALUE]", "column[public.dest.a]"],
        ["column[public.items.b]", "window[FIRST_VALUE]", "column[public.dest.b]"],
    ]


@pytest.mark.parametrize("fields", ["star", "named"], ids=["star", "named-fields"])
def test__star_expression_on_jsonb_populate_record(holder, fields):
    record = "(jsonb_populate_record(NULL::public.items, to_jsonb(p)))"
    projections = f"{record}.*" if fields == "star" else f"{record}.a, {record}.b"
    h = holder(sql=COMPOSITE_STAR_SQL.format(query=f"SELECT {projections} FROM items p"), dialect=DIALECT)

    record = "(JSONB_POPULATE_RECORD(CAST(NULL AS public.items), TO_JSONB(p)))"
    assert h.holders[-1].transformed.statement.sql(dialect=DIALECT) == (
        f"INSERT INTO public.dest (a, b) SELECT {record}.a AS a, {record}.b AS b FROM public.items AS p"
    )
    assert sorted(h.paths) == [
        ["column[public.items.*]", "function[TO_JSONB]", "function[JSONB_POPULATE_RECORD]", "column[public.dest.a]"],
        ["column[public.items.*]", "function[TO_JSONB]", "function[JSONB_POPULATE_RECORD]", "column[public.dest.b]"],
        ["null[NULL]", "function[CAST]", "function[JSONB_POPULATE_RECORD]", "column[public.dest.a]"],
        ["null[NULL]", "function[CAST]", "function[JSONB_POPULATE_RECORD]", "column[public.dest.b]"],
    ]


def test__star_expression_on_nested_composite_field(holder):
    sql = """
    CREATE TABLE items (a INT, b TEXT);
    CREATE TYPE wrapper AS (r items, tag TEXT);
    CREATE TABLE dest (a INT, b TEXT);
    INSERT INTO dest SELECT ((s.w).r).* FROM (SELECT ROW(ROW(p.*)::items, 'x')::wrapper AS w FROM items p) s;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.holders[-1].transformed.statement.sql(dialect=DIALECT) == (
        "INSERT INTO public.dest (a, b) SELECT ((s.w).r).a AS a, ((s.w).r).b AS b "
        "FROM (SELECT CAST(ROW(CAST(ROW(p.a, p.b) AS items), 'x') AS wrapper) AS w FROM public.items AS p) AS s"
    )
    assert h.paths == [
        ["column[public.items.a]", "row[]", "row[]", "column[s.w]", "column[public.dest.a]"],
        ["column[public.items.b]", "row[]", "row[]", "column[s.w]", "column[public.dest.b]"],
    ]


# TODO: candidate for simplification
def test__star_expression_on_nested_field_of_a_scalar_subquery(holder):
    sql = """
    CREATE TABLE items (a INT, b TEXT);
    CREATE TABLE batches (r items);
    CREATE TABLE dest (a INT, b TEXT);
    INSERT INTO dest SELECT ((SELECT q FROM batches q LIMIT 1).r).*;
    """
    h = holder(sql=sql, dialect=DIALECT)

    result = "((SELECT q AS q FROM public.batches AS q LIMIT 1).r)"
    assert h.holders[-1].transformed.statement.sql(dialect=DIALECT) == (
        f"INSERT INTO public.dest (a, b) SELECT {result}.a AS a, {result}.b AS b"
    )
    # Known limitation: the outer `.a`/`.b` of a field access on a subquery isn't popped, so the leaves cross.
    assert h.paths == [
        [f"column[public.batches.r:{source}]", f"column[public.dest.{dest}]"]
        for source in ("a", "b")
        for dest in ("a", "b")
    ]


def test__star_expression_after_composite_text_round_trip(holder):
    h = holder(sql=COMPOSITE_STAR_SQL.format(query="SELECT ((p::text)::public.items).* FROM items p"), dialect=DIALECT)

    assert h.holders[-1].transformed.statement.sql(dialect=DIALECT) == (
        "INSERT INTO public.dest (a, b) SELECT (CAST(CAST(p AS TEXT) AS public.items)).a AS a, "
        "(CAST(CAST(p AS TEXT) AS public.items)).b AS b FROM public.items AS p"
    )
    assert h.paths == [
        ["column[public.items.*]", "function[CAST]", "function[CAST]", "column[public.dest.a]"],
        ["column[public.items.*]", "function[CAST]", "function[CAST]", "column[public.dest.b]"],
    ]


def test__star_expression_on_composite_array_element(holder):
    sql = """
    CREATE TYPE pair AS (a INT, b TEXT);
    CREATE TABLE batches (payload pair[]);
    CREATE TABLE dest (a INT, b TEXT);
    INSERT INTO dest SELECT (p.payload)[1].* FROM batches p;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.holders[-1].transformed.statement.sql(dialect=DIALECT) == (
        "INSERT INTO public.dest (a, b) SELECT (p.payload)[1].a AS a, (p.payload)[1].b AS b FROM public.batches AS p"
    )
    assert h.paths == [
        ["column[public.batches.payload]", "column[public.dest.a]"],
        ["column[public.batches.payload]", "column[public.dest.b]"],
    ]


def test__star_expression_on_array_aggregate_element(holder):
    h = holder(sql=COMPOSITE_STAR_SQL.format(query="SELECT ((SELECT ARRAY_AGG(p) FROM items p))[1].*"), dialect=DIALECT)

    value = "(SELECT ARRAY_AGG(p) AS _col_0 FROM public.items AS p)[1]"
    assert h.holders[-1].transformed.statement.sql(dialect=DIALECT) == (
        f"INSERT INTO public.dest (a, b) SELECT {value}.a AS a, {value}.b AS b"
    )
    assert h.paths == [
        ["column[public.items.*]", "function[ARRAY_AGG]", "column[public.dest.a]"],
        ["column[public.items.*]", "function[ARRAY_AGG]", "column[public.dest.b]"],
    ]


def test__star_expression_on_set_returning_unnest(holder):
    sql = """
    CREATE TYPE pair AS (a INT, b TEXT);
    CREATE TABLE batches (payload pair[]);
    CREATE TABLE dest (a INT, b TEXT);
    INSERT INTO dest SELECT (UNNEST(p.payload)).* FROM batches p;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.holders[-1].transformed.statement.sql(dialect=DIALECT) == (
        "INSERT INTO public.dest (a, b) SELECT (UNNEST(p.payload)).a AS a, "
        "(UNNEST(p.payload)).b AS b FROM public.batches AS p"
    )
    assert h.paths == [
        ["column[public.batches.payload]", "function[UNNEST]", "column[public.dest.a]"],
        ["column[public.batches.payload]", "function[UNNEST]", "column[public.dest.b]"],
    ]


@pytest.mark.parametrize(
    "query, transformed",
    [
        (
            "SELECT (SELECT p.* FROM items p LIMIT 1).*",
            "SELECT (SELECT p.a AS a, p.b AS b FROM public.items AS p LIMIT 1).* AS a",
        ),
        (
            "SELECT (SELECT ROW(p.*) FROM items p LIMIT 1).*",
            "SELECT (SELECT ROW(p.a, p.b) AS _col_0 FROM public.items AS p LIMIT 1).* AS a",
        ),
        (
            "WITH c AS (SELECT p.* FROM items p) SELECT (SELECT c FROM c LIMIT 1).*",
            "WITH c AS (SELECT p.a AS a, p.b AS b FROM public.items AS p) SELECT (SELECT c AS c FROM c AS c LIMIT 1).* AS a",
        ),
        (
            "SELECT (SELECT p.a FROM items p LIMIT 1).*",
            "SELECT (SELECT p.a AS a FROM public.items AS p LIMIT 1).* AS a",
        ),
    ],
    ids=["multi-column", "anonymous-record", "cte-record", "scalar"],
)
def test__star_expression_leaves_non_expandable_subqueries_alone(holder, query, transformed):
    h = holder(sql=COMPOSITE_STAR_SQL.format(query=query), dialect=DIALECT)

    assert h.holders[-1].transformed.statement.sql(dialect=DIALECT) == f"INSERT INTO public.dest (a) {transformed}"
    assert h.paths == [["star[*]", "column[public.dest.a]"]]


@pytest.mark.parametrize("host, node", [("CONCAT({})", "function[CONCAT]"), ("ARRAY[{}]", "array[]")])
def test__star_expression_does_not_expand_in_scalar_positions(holder, host, node):
    expression = host.format("(p).*")
    h = holder(sql=COMPOSITE_STAR_SQL.format(query=f"SELECT {expression} FROM items p"), dialect=DIALECT)

    assert h.holders[-1].transformed.statement.sql(dialect=DIALECT) == (
        f"INSERT INTO public.dest (a) SELECT {expression} AS a FROM public.items AS p"
    )
    assert h.paths == [["star[*]", node, "column[public.dest.a]"]]


def test__star_expression_on_table_row(holder):
    sql = """
    CREATE TABLE items (b TEXT, a INT);
    CREATE TABLE dest (label TEXT, id INT);
    INSERT INTO dest SELECT ((p)).* FROM items p;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.holders[-1].transformed.statement.sql(dialect=DIALECT) == (
        "INSERT INTO public.dest (label, id) SELECT p.b AS label, p.a AS id FROM public.items AS p"
    )
    assert sorted(h.paths) == [
        ["column[public.items.a]", "column[public.dest.id]"],
        ["column[public.items.b]", "column[public.dest.label]"],
    ]


def test__star_expression_prefers_composite_column_to_row_alias(holder):
    sql = """
    CREATE TYPE pair AS (x INT, y TEXT);
    CREATE TABLE items (p pair, unused INT);
    CREATE TABLE dest (x INT, y TEXT);
    INSERT INTO dest SELECT (p).* FROM items p;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.holders[-1].transformed.statement.sql(dialect=DIALECT) == (
        "INSERT INTO public.dest (x, y) SELECT (p.p).x AS x, (p.p).y AS y FROM public.items AS p"
    )
    assert h.paths == [
        ["column[public.items.p:x]", "column[public.dest.x]"],
        ["column[public.items.p:y]", "column[public.dest.y]"],
    ]


def test__star_expression_over_non_lateral_unnest_alias(holder):
    sql = """
    CREATE TABLE dest (first_name TEXT, last_name TEXT);
    CREATE TYPE person AS (first_name TEXT, last_name TEXT);
    INSERT INTO dest (first_name, last_name) SELECT (p).* FROM unnest(ARRAY[ROW('Ann', 'Lee')::person]) AS p;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.holders[-1].transformed.statement.sql(dialect=DIALECT) == (
        "INSERT INTO public.dest (first_name, last_name) SELECT p.first_name AS first_name, p.last_name AS last_name FROM UNNEST(ARRAY[CAST(ROW('Ann', 'Lee') AS person)]) AS p(first_name, last_name)"
    )
    assert sorted(h.paths) == sorted([
        [
            'literal["Ann"]',
            "row[]",
            "array[]",
            "function[UNNEST]",
            "column[p.first_name]",
            "column[public.dest.first_name]",
        ],
        [
            'literal["Lee"]',
            "row[]",
            "array[]",
            "function[UNNEST]",
            "column[p.first_name]",
            "column[public.dest.first_name]",
        ],
        [
            'literal["Ann"]',
            "row[]",
            "array[]",
            "function[UNNEST]",
            "column[p.last_name]",
            "column[public.dest.last_name]",
        ],
        [
            'literal["Lee"]',
            "row[]",
            "array[]",
            "function[UNNEST]",
            "column[p.last_name]",
            "column[public.dest.last_name]",
        ],
    ])


def test__star_expression_over_unnest_of_scalar_subquery_array_agg(holder):
    sql = """
    CREATE TABLE users (first_name TEXT, last_name TEXT);
    CREATE TYPE person AS (first_name TEXT, last_name TEXT);
    CREATE TABLE dest (first_name TEXT, last_name TEXT);
    INSERT INTO dest (first_name, last_name) SELECT (p).* FROM unnest((SELECT array_agg(ROW(u.*)::person) FROM users u)) AS p;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.holders[-1].transformed.statement.sql(dialect=DIALECT) == (
        "INSERT INTO public.dest (first_name, last_name) SELECT p.first_name AS first_name, p.last_name AS last_name "
        "FROM UNNEST((SELECT ARRAY_AGG(CAST(ROW(u.first_name, u.last_name) AS person)) AS _col_0 FROM public.users AS u)) AS p(first_name, last_name)"
    )
    assert sorted(h.paths) == sorted([
        [
            "column[public.users.first_name]",
            "row[]",
            "function[ARRAY_AGG]",
            "function[UNNEST]",
            "column[p.first_name]",
            "column[public.dest.first_name]",
        ],
        [
            "column[public.users.last_name]",
            "row[]",
            "function[ARRAY_AGG]",
            "function[UNNEST]",
            "column[p.first_name]",
            "column[public.dest.first_name]",
        ],
        [
            "column[public.users.first_name]",
            "row[]",
            "function[ARRAY_AGG]",
            "function[UNNEST]",
            "column[p.last_name]",
            "column[public.dest.last_name]",
        ],
        [
            "column[public.users.last_name]",
            "row[]",
            "function[ARRAY_AGG]",
            "function[UNNEST]",
            "column[p.last_name]",
            "column[public.dest.last_name]",
        ],
    ])


def test__star_expression_over_unnest_of_array_select_row_constructor(holder):
    sql = """
    CREATE TABLE users (first_name TEXT, last_name TEXT);
    CREATE TYPE person AS (first_name TEXT, last_name TEXT);
    CREATE TABLE dest (first_name TEXT, last_name TEXT);
    INSERT INTO dest (first_name, last_name) SELECT (p).* FROM unnest(ARRAY(SELECT ROW(u.*)::person FROM users u)) AS p;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.holders[-1].transformed.statement.sql(dialect=DIALECT) == (
        "INSERT INTO public.dest (first_name, last_name) SELECT p.first_name AS first_name, p.last_name AS last_name "
        "FROM UNNEST(ARRAY(SELECT CAST(ROW(u.first_name, u.last_name) AS person) AS row FROM public.users AS u)) AS p(first_name, last_name)"
    )
    assert sorted(h.paths) == sorted([
        [
            "column[public.users.first_name]",
            "row[]",
            "array[]",
            "function[UNNEST]",
            "column[p.first_name]",
            "column[public.dest.first_name]",
        ],
        [
            "column[public.users.last_name]",
            "row[]",
            "array[]",
            "function[UNNEST]",
            "column[p.first_name]",
            "column[public.dest.first_name]",
        ],
        [
            "column[public.users.first_name]",
            "row[]",
            "array[]",
            "function[UNNEST]",
            "column[p.last_name]",
            "column[public.dest.last_name]",
        ],
        [
            "column[public.users.last_name]",
            "row[]",
            "array[]",
            "function[UNNEST]",
            "column[p.last_name]",
            "column[public.dest.last_name]",
        ],
    ])


def test__star_expression_over_rows_from_unnest_of_row_literal(holder):
    sql = """
    CREATE TYPE person AS (first_name TEXT, last_name TEXT);
    CREATE TABLE dest (first_name TEXT, last_name TEXT);
    INSERT INTO dest (first_name, last_name) SELECT (p).* FROM ROWS FROM (unnest(ARRAY[ROW('Ann', 'Lee')::person])) AS p;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.holders[-1].transformed.statement.sql(dialect=DIALECT) == (
        "INSERT INTO public.dest (first_name, last_name) SELECT p.first_name AS first_name, p.last_name AS last_name "
        "FROM ROWS FROM (UNNEST(ARRAY[CAST(ROW('Ann', 'Lee') AS person)])) AS p(first_name, last_name)"
    )
    assert sorted(h.paths) == sorted([
        [
            'literal["Ann"]',
            "row[]",
            "array[]",
            "function[UNNEST]",
            "column[p.first_name]",
            "column[public.dest.first_name]",
        ],
        [
            'literal["Lee"]',
            "row[]",
            "array[]",
            "function[UNNEST]",
            "column[p.first_name]",
            "column[public.dest.first_name]",
        ],
        [
            'literal["Ann"]',
            "row[]",
            "array[]",
            "function[UNNEST]",
            "column[p.last_name]",
            "column[public.dest.last_name]",
        ],
        [
            'literal["Lee"]',
            "row[]",
            "array[]",
            "function[UNNEST]",
            "column[p.last_name]",
            "column[public.dest.last_name]",
        ],
    ])


@pytest.mark.parametrize(
    "source, transformed",
    [
        ("users u CROSS JOIN LATERAL (SELECT u AS u) s", "public.users AS u CROSS JOIN LATERAL (SELECT u AS u) AS s"),
        ("users u, LATERAL (SELECT u) s", "public.users AS u, LATERAL (SELECT u AS u) AS s"),
    ],
    ids=["cross-join-aliased", "comma-unaliased"],
)
def test__star_expression_over_lateral_subquery_selecting_outer_whole_row_alias(holder, source, transformed):
    sql = f"""
    CREATE TABLE users (first_name TEXT, last_name TEXT);
    CREATE TABLE dest (first_name TEXT, last_name TEXT);
    INSERT INTO dest (first_name, last_name) SELECT (s.u).* FROM {source};
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.holders[-1].transformed.statement.sql(dialect=DIALECT) == (
        "INSERT INTO public.dest (first_name, last_name) SELECT (s.u).first_name AS first_name, (s.u).last_name AS last_name "
        f"FROM {transformed}"
    )
    assert h.paths == [
        ["column[public.users.*]", "column[s.u]", "column[public.dest.first_name]"],
        ["column[public.users.*]", "column[s.u]", "column[public.dest.last_name]"],
    ]


def test__star_expression_over_lateral_values_derived_table_selecting_outer_alias(holder):
    sql = """
    CREATE TABLE users (first_name TEXT, last_name TEXT);
    CREATE TABLE target (first_name TEXT, last_name TEXT);
    INSERT INTO public.target (first_name, last_name) 
    SELECT s.* FROM public.users u CROSS JOIN LATERAL (SELECT v.* FROM (VALUES (u.first_name, u.last_name)) v(first_name, last_name)) s;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.holders[-1].transformed.statement.sql(dialect=DIALECT) == (
        "INSERT INTO public.target (first_name, last_name) SELECT s.first_name AS first_name, "
        "s.last_name AS last_name FROM public.users AS u CROSS JOIN LATERAL (SELECT v.first_name AS first_name, "
        "v.last_name AS last_name FROM (SELECT u.first_name AS first_name, u.last_name AS last_name) AS v) AS s"
    )
    assert h.paths == [
        [
            "column[public.users.first_name]",
            "column[v.first_name]",
            "column[s.first_name]",
            "column[public.target.first_name]",
        ],
        [
            "column[public.users.last_name]",
            "column[v.last_name]",
            "column[s.last_name]",
            "column[public.target.last_name]",
        ],
    ]


def test__star_expression_over_lateral_derived_table_selecting_outer_whole_row_star(holder):
    sql = """
    CREATE TABLE users (first_name TEXT, last_name TEXT);
    CREATE TABLE target (first_name TEXT, last_name TEXT);
    INSERT INTO public.target (first_name, last_name)
    SELECT s.* FROM public.users u CROSS JOIN LATERAL (SELECT v.* FROM (SELECT u.*) v) s;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.holders[-1].transformed.statement.sql(dialect=DIALECT) == (
        "INSERT INTO public.target (first_name, last_name) SELECT s.first_name AS first_name, s.last_name AS last_name "
        "FROM public.users AS u CROSS JOIN LATERAL (SELECT v.first_name AS first_name, v.last_name AS last_name "
        "FROM (SELECT u.first_name AS first_name, u.last_name AS last_name) AS v) AS s"
    )
    assert h.paths == [
        [
            "column[public.users.first_name]",
            "column[v.first_name]",
            "column[s.first_name]",
            "column[public.target.first_name]",
        ],
        [
            "column[public.users.last_name]",
            "column[v.last_name]",
            "column[s.last_name]",
            "column[public.target.last_name]",
        ],
    ]


def test__star_expression_over_lateral_nested_cte_selecting_outer_whole_row_star(holder):
    sql = """
    CREATE TABLE users (first_name TEXT, last_name TEXT);
    CREATE TABLE target (first_name TEXT, last_name TEXT);
    INSERT INTO public.target (first_name, last_name)
    SELECT s.* FROM public.users u CROSS JOIN LATERAL (WITH x AS (SELECT u.*) SELECT x.* FROM x) s;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.holders[-1].transformed.statement.sql(dialect=DIALECT) == (
        "INSERT INTO public.target (first_name, last_name) SELECT s.first_name AS first_name, s.last_name AS last_name "
        "FROM public.users AS u CROSS JOIN LATERAL (WITH x AS (SELECT u.first_name AS first_name, u.last_name AS last_name) "
        "SELECT x.first_name AS first_name, x.last_name AS last_name FROM x AS x) AS s"
    )
    assert h.paths == [
        [
            "column[public.users.first_name]",
            "column[x.first_name]",
            "column[s.first_name]",
            "column[public.target.first_name]",
        ],
        [
            "column[public.users.last_name]",
            "column[x.last_name]",
            "column[s.last_name]",
            "column[public.target.last_name]",
        ],
    ]


def test__star_expression_over_lateral_derived_table_nested_cte_selecting_outer_whole_row_star(holder):
    sql = """
    CREATE TABLE users (first_name TEXT, last_name TEXT);
    CREATE TABLE target (first_name TEXT, last_name TEXT);
    INSERT INTO public.target (first_name, last_name)
    SELECT s.* FROM public.users u CROSS JOIN LATERAL (SELECT x.* FROM (WITH y AS (SELECT u.*) SELECT y.* FROM y) x) s;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.holders[-1].transformed.statement.sql(dialect=DIALECT) == (
        "INSERT INTO public.target (first_name, last_name) SELECT s.first_name AS first_name, s.last_name AS last_name "
        "FROM public.users AS u CROSS JOIN LATERAL (SELECT x.first_name AS first_name, x.last_name AS last_name "
        "FROM (WITH y AS (SELECT u.first_name AS first_name, u.last_name AS last_name) "
        "SELECT y.first_name AS first_name, y.last_name AS last_name FROM y AS y) AS x) AS s"
    )
    assert h.paths == [
        [
            "column[public.users.first_name]",
            "column[y.first_name]",
            "column[x.first_name]",
            "column[s.first_name]",
            "column[public.target.first_name]",
        ],
        [
            "column[public.users.last_name]",
            "column[y.last_name]",
            "column[x.last_name]",
            "column[s.last_name]",
            "column[public.target.last_name]",
        ],
    ]


def test__star_expression_in_update_set_from_subquery_selecting_derived_table_star(holder):
    sql = """
    CREATE TABLE users (first_name TEXT, last_name TEXT);
    CREATE TABLE target (first_name TEXT, last_name TEXT);
    UPDATE public.target t SET (first_name, last_name) = (SELECT s.* FROM (SELECT u.* FROM public.users u) s LIMIT 1);
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.holders[-1].transformed.statement.sql(dialect=DIALECT) == (
        "INSERT INTO public.target AS t (first_name, last_name) SELECT u.first_name AS first_name, "
        "u.last_name AS last_name FROM public.users AS u"
    )
    assert h.paths == [
        ["column[public.users.first_name]", "column[public.target.first_name]"],
        ["column[public.users.last_name]", "column[public.target.last_name]"],
    ]


def test__star_expression_in_update_set_from_subquery_selecting_lateral_star(holder):
    sql = """
    CREATE TABLE users (first_name TEXT, last_name TEXT);
    CREATE TABLE target (first_name TEXT, last_name TEXT);
    UPDATE public.target t SET (first_name, last_name) = (SELECT s.* FROM public.users u CROSS JOIN LATERAL (SELECT (u).*) s LIMIT 1);
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.holders[-1].transformed.statement.sql(dialect=DIALECT) == (
        "INSERT INTO public.target AS t (first_name, last_name) SELECT s.first_name AS first_name, "
        "s.last_name AS last_name FROM public.users AS u CROSS JOIN LATERAL "
        "(SELECT u.first_name AS first_name, u.last_name AS last_name) AS s"
    )
    assert h.paths == [
        ["column[public.users.first_name]", "column[s.first_name]", "column[public.target.first_name]"],
        ["column[public.users.last_name]", "column[s.last_name]", "column[public.target.last_name]"],
    ]


def test__star_expression_keeps_composite_column_access_next_to_row_constructor(holder):
    sql = """
    CREATE TYPE pair AS (x INT, y TEXT);
    CREATE TYPE tag AS (v INT);
    CREATE TABLE items (p pair);
    CREATE TABLE dest (x INT, y TEXT, r tag);
    INSERT INTO dest SELECT (p).*, ROW(9)::tag FROM items i;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.holders[-1].transformed.statement.sql(dialect=DIALECT) == (
        "INSERT INTO public.dest (x, y, r) SELECT (i.p).x AS x, (i.p).y AS y, CAST(ROW(9) AS tag) AS r FROM public.items AS i"
    )
    assert sorted(h.paths) == [
        ["column[public.items.p:x]", "column[public.dest.x]"],
        ["column[public.items.p:y]", "column[public.dest.y]"],
        ["literal[9]", "row[]", "column[public.dest.r:v]"],
    ]


def test__star_count_whole_row_on_inner_join(holder):
    sql = WHOLE_ROW_ARGUMENT_SQL.format(expression="COUNT(p.*)", join="INNER JOIN", condition="q.a = p.a")
    h = holder(sql=sql, dialect=DIALECT)

    assert h.holders[-1].transformed.statement.sql(dialect=DIALECT) == (
        "INSERT INTO public.dest (result) SELECT COUNT(p) AS result "
        "FROM public.items AS q INNER JOIN public.items AS p ON p.a = q.a"
    )
    assert h.paths == [["column[public.items.*]", "function[COUNT]", "column[public.dest.result]"]]


@pytest.mark.parametrize("join, alias", [("LEFT JOIN", "p"), ("RIGHT JOIN", "q"), ("FULL JOIN", "p")])
def test__star_count_whole_row_on_nullable_side_of_outer_join(holder, join, alias):
    sql = WHOLE_ROW_ARGUMENT_SQL.format(expression=f"COUNT({alias}.*)", join=join, condition="FALSE")
    h = holder(sql=sql, dialect=DIALECT)

    assert h.holders[-1].transformed.statement.sql(dialect=DIALECT) == (
        f"INSERT INTO public.dest (result) SELECT COUNT({alias}.*) AS result "
        f"FROM public.items AS q {join} public.items AS p ON FALSE"
    )
    assert h.paths == [[f"star[{alias}]", "function[COUNT]", "column[public.dest.result]"]]
    assert any(f"properties=[source={alias}]" in name for name in h.nodes_full if name.startswith("star["))


def test__star_count_whole_row_in_nested_outer_join(holder):
    sql = """
    CREATE TABLE items (a INT, b TEXT);
    CREATE TABLE dest (result TEXT);
    INSERT INTO dest SELECT COUNT(p.*) FROM items q LEFT JOIN (items p CROSS JOIN items r) ON FALSE;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.holders[-1].transformed.statement.sql(dialect=DIALECT) == (
        "INSERT INTO public.dest (result) SELECT COUNT(p.*) AS result "
        "FROM public.items AS q LEFT JOIN (public.items AS p CROSS JOIN public.items AS r) ON FALSE"
    )
    assert h.paths == [["star[p]", "function[COUNT]", "column[public.dest.result]"]]


def test__star_count_whole_row_on_preserved_side_of_outer_join(holder):
    sql = WHOLE_ROW_ARGUMENT_SQL.format(expression="COUNT(q.*)", join="LEFT JOIN", condition="FALSE")
    h = holder(sql=sql, dialect=DIALECT)

    assert h.holders[-1].transformed.statement.sql(dialect=DIALECT) == (
        "INSERT INTO public.dest (result) SELECT COUNT(q) AS result "
        "FROM public.items AS q LEFT JOIN public.items AS p ON FALSE"
    )
    assert h.paths == [["column[public.items.*]", "function[COUNT]", "column[public.dest.result]"]]


def test__star_count_whole_row_keeps_alias_that_a_column_shadows(holder):
    sql = """
    CREATE TABLE items (a INT, b TEXT);
    CREATE TABLE shadow (p INT);
    CREATE TABLE dest (result TEXT);
    INSERT INTO dest SELECT COUNT(p.*) FROM items p CROSS JOIN shadow s;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.holders[-1].transformed.statement.sql(dialect=DIALECT) == (
        "INSERT INTO public.dest (result) SELECT COUNT(p.*) AS result "
        "FROM public.items AS p CROSS JOIN public.shadow AS s"
    )
    assert h.paths == [["column[public.items.*]", "function[COUNT]", "column[public.dest.result]"]]


def test__star_count_whole_row_keeps_alias_that_a_system_column_shadows(holder):
    sql = """
    CREATE TABLE items (a INT, b TEXT);
    CREATE TABLE dest (result BIGINT);
    INSERT INTO dest SELECT COUNT(ctid.*) FROM items ctid;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.holders[-1].transformed.statement.sql(dialect=DIALECT) == (
        "INSERT INTO public.dest (result) SELECT COUNT(ctid.*) AS result FROM public.items AS ctid"
    )
    assert h.paths == [["column[public.items.*]", "function[COUNT]", "column[public.dest.result]"]]


def test__star_function_star_is_one_whole_row_argument(holder):
    sql = WHOLE_ROW_ARGUMENT_SQL.format(expression="CONCAT(1, p.*, 2)", join="INNER JOIN", condition="q.a = p.a")
    h = holder(sql=sql, dialect=DIALECT)

    assert h.holders[-1].transformed.statement.sql(dialect=DIALECT) == (
        "INSERT INTO public.dest (result) SELECT CONCAT(1, p, 2) AS result "
        "FROM public.items AS q INNER JOIN public.items AS p ON p.a = q.a"
    )
    assert h.paths == [
        ["literal[1]", "function[CONCAT]", "column[public.dest.result]"],
        ["column[public.items.*]", "function[CONCAT]", "column[public.dest.result]"],
        ["literal[2]", "function[CONCAT]", "column[public.dest.result]"],
    ]


def test__star_whole_row_star_in_aggregate_order_by(holder):
    sql = WHOLE_ROW_ARGUMENT_SQL.format(
        expression="ARRAY_AGG(p.* ORDER BY p.*)", join="INNER JOIN", condition="q.a = p.a"
    )
    h = holder(sql=sql, dialect=DIALECT)

    assert h.holders[-1].transformed.statement.sql(dialect=DIALECT) == (
        "INSERT INTO public.dest (result) SELECT ARRAY_AGG(p ORDER BY p) AS result "
        "FROM public.items AS q INNER JOIN public.items AS p ON p.a = q.a"
    )
    assert h.paths == [["column[public.items.*]", "function[ARRAY_AGG]", "column[public.dest.result]"]]


def test__star_count_unqualified_star_is_unchanged(holder):
    sql = WHOLE_ROW_ARGUMENT_SQL.format(expression="COUNT(*)", join="LEFT JOIN", condition="FALSE")
    h = holder(sql=sql, dialect=DIALECT)

    assert h.holders[-1].transformed.statement.sql(dialect=DIALECT) == (
        "INSERT INTO public.dest (result) SELECT COUNT(*) AS result "
        "FROM public.items AS q LEFT JOIN public.items AS p ON FALSE"
    )
    assert h.paths == [["star[*]", "function[COUNT]", "column[public.dest.result]"]]


def test__star_array_whole_row_star_is_unchanged(holder):
    sql = WHOLE_ROW_ARGUMENT_SQL.format(expression="ARRAY[p.*]", join="LEFT JOIN", condition="FALSE")
    h = holder(sql=sql, dialect=DIALECT)

    assert h.holders[-1].transformed.statement.sql(dialect=DIALECT) == (
        "INSERT INTO public.dest (result) SELECT ARRAY[p.*] AS result "
        "FROM public.items AS q LEFT JOIN public.items AS p ON FALSE"
    )
    assert h.paths == [["star[p]", "array[]", "column[public.dest.result]"]]


UNNEST_ROW_SQL = """
    CREATE TYPE person AS (first_name TEXT, last_name TEXT);
    CREATE TABLE users (first_name TEXT, last_name TEXT);
    CREATE TABLE target (first_name TEXT, last_name TEXT);
    INSERT INTO target SELECT (s.p).* FROM (SELECT p FROM {source}) s;
"""


@pytest.mark.parametrize(
    "source, transformed_source",
    [
        (
            "unnest(ARRAY[ROW('Ann', 'Lee')::person]) AS p",
            "UNNEST(ARRAY[CAST(ROW('Ann', 'Lee') AS person)]) AS p(first_name, last_name)",
        ),
        (
            "unnest(ARRAY[ROW('Ann', 'Lee')::person]) AS p WHERE TRUE",
            "UNNEST(ARRAY[CAST(ROW('Ann', 'Lee') AS person)]) AS p(first_name, last_name)",
        ),
        (
            "ROWS FROM (unnest(ARRAY[ROW('Ann', 'Lee')::person])) AS p WHERE TRUE",
            "ROWS FROM (UNNEST(ARRAY[CAST(ROW('Ann', 'Lee') AS person)])) AS p(first_name, last_name)",
        ),
    ],
    ids=["unnest", "unnest-where", "rows-from"],
)
def test__star_expression_on_derived_table_selecting_unnest_alias(holder, source, transformed_source):
    h = holder(sql=UNNEST_ROW_SQL.format(source=source), dialect=DIALECT)

    assert h.holders[-1].transformed.statement.sql(dialect=DIALECT) == (
        "INSERT INTO public.target (first_name, last_name) SELECT (p).first_name AS first_name, "
        f"(p).last_name AS last_name FROM {transformed_source}"
    )
    assert h.paths == [
        [
            f'literal["{value}"]',
            "row[]",
            "array[]",
            "function[UNNEST]",
            f"column[p.{field}]",
            f"column[public.target.{field}]",
        ]
        for field in ("first_name", "last_name")
        for value in ("Ann", "Lee")
    ]


def test__star_expression_on_derived_table_selecting_lateral_unnest_alias(holder):
    h = holder(
        sql=UNNEST_ROW_SQL.format(source="users u CROSS JOIN LATERAL unnest(ARRAY[ROW(u.*)::person]) AS p"),
        dialect=DIALECT,
    )

    assert h.holders[-1].transformed.statement.sql(dialect=DIALECT) == (
        "INSERT INTO public.target (first_name, last_name) SELECT (p).first_name AS first_name, "
        "(p).last_name AS last_name FROM public.users AS u CROSS JOIN LATERAL "
        "UNNEST(ARRAY[CAST(ROW(u.first_name, u.last_name) AS person)]) AS p(first_name, last_name)"
    )
    # Known limitation: the elements of an array aren't tracked, so every row field reaches every output
    assert h.paths == [
        [
            f"column[public.users.{source}]",
            "row[]",
            "array[]",
            "function[UNNEST]",
            f"column[p.{field}]",
            f"column[public.target.{field}]",
        ]
        for source in ("first_name", "last_name")
        for _ in range(4)
        for field in ("first_name", "last_name")
    ]


ALIAS_COLUMN_LIST_SQL = """
CREATE TYPE person AS (first_name TEXT, last_name TEXT);
CREATE TABLE users (first_name TEXT, last_name TEXT);
CREATE TABLE target (first_name TEXT, last_name TEXT);
INSERT INTO public.target (first_name, last_name) {query};
"""


def test__star_expression_on_derived_table_column_renamed_by_alias_column_list(holder):
    h = holder(
        sql=ALIAS_COLUMN_LIST_SQL.format(
            query="SELECT (q.r).* FROM (SELECT ROW(u.*)::person AS x FROM public.users u) AS q(r)"
        ),
        dialect=DIALECT,
    )

    assert h.holders[-1].transformed.statement.sql(dialect=DIALECT) == (
        "INSERT INTO public.target (first_name, last_name) "
        "SELECT (q.r).first_name AS first_name, (q.r).last_name AS last_name FROM ("
        "SELECT CAST(ROW(u.first_name, u.last_name) AS person) AS r FROM public.users AS u) AS q"
    )
    assert h.paths == [
        ["column[public.users.first_name]", "row[]", "column[q.r]", "column[public.target.first_name]"],
        ["column[public.users.last_name]", "row[]", "column[q.r]", "column[public.target.last_name]"],
    ]


def test__star_expression_on_row_literal_column_renamed_by_alias_column_list(holder):
    h = holder(
        sql=ALIAS_COLUMN_LIST_SQL.format(query="SELECT (q.r).* FROM (SELECT ROW('Ann', 'Lee')::person AS x) AS q(r)"),
        dialect=DIALECT,
    )

    assert h.holders[-1].transformed.statement.sql(dialect=DIALECT) == (
        "INSERT INTO public.target (first_name, last_name) "
        "SELECT (q.r).first_name AS first_name, (q.r).last_name AS last_name "
        "FROM (SELECT CAST(ROW('Ann', 'Lee') AS person) AS r) AS q"
    )
    assert h.paths == [
        ['literal["Ann"]', "row[]", "column[q.r]", "column[public.target.first_name]"],
        ['literal["Lee"]', "row[]", "column[q.r]", "column[public.target.last_name]"],
    ]


def test__star_expression_on_cte_column_renamed_by_alias_column_list(holder):
    h = holder(
        sql=ALIAS_COLUMN_LIST_SQL.format(
            query="WITH c(r) AS (SELECT ROW(u.*)::person AS x FROM public.users u) SELECT (c.r).* FROM c"
        ),
        dialect=DIALECT,
    )

    assert h.holders[-1].transformed.statement.sql(dialect=DIALECT) == (
        "INSERT INTO public.target (first_name, last_name) "
        "WITH c AS (SELECT CAST(ROW(u.first_name, u.last_name) AS person) AS r FROM public.users AS u) "
        "SELECT (c.r).first_name AS first_name, (c.r).last_name AS last_name FROM c AS c"
    )
    assert h.paths == [
        ["column[public.users.first_name]", "row[]", "column[c.r]", "column[public.target.first_name]"],
        ["column[public.users.last_name]", "row[]", "column[c.r]", "column[public.target.last_name]"],
    ]
