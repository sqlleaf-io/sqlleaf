import os
import sys

import pytest
from sqlglot import exp, parse_one

from sqlleaf.mappings import ObjectMapping
from sqlleaf.processors.binder import RelationBinder
from tests.new_fixtures import holder as holder

sys.path.append(os.path.join(os.path.dirname(__file__), "..", "..", ".."))

DIALECT = "postgres"

COMMON_SQL = """
CREATE TYPE my_type AS (a INT, b TEXT, c FLOAT);
CREATE TABLE t1 (a INT, b TEXT, c FLOAT);
CREATE TABLE dest (a INT, b TEXT, c FLOAT);
"""


def test__row_source_columns_from_scalar_function(holder):
    sql = """
    CREATE TABLE dest (a INT);
    INSERT INTO dest SELECT f.* FROM generate_series(1, 2) f;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.holders[-1].transformed.statement.sql(dialect=DIALECT) == (
        "INSERT INTO public.dest (a) SELECT f.f AS a FROM GENERATE_SERIES(1, 2) AS f(f)"
    )
    assert h.paths == [
        ["literal[1]", "function[GENERATE_SERIES]", "column[f.f]", "column[public.dest.a]"],
        ["literal[2]", "function[GENERATE_SERIES]", "column[f.f]", "column[public.dest.a]"],
    ]


def test__row_source_columns_from_registered_composite_udf(holder):
    sql = """
    CREATE TABLE users (first_name TEXT, last_name TEXT);
    CREATE TABLE target (first_name TEXT, last_name TEXT);
    CREATE FUNCTION public.get_users() RETURNS users AS $$ SELECT m.* FROM users m $$ LANGUAGE SQL;
    INSERT INTO target SELECT f.* FROM get_users() f;
    """
    h = holder(sql=sql, dialect=DIALECT)
    mapping = h.holders[-1].original.object_mapping
    statement = parse_one("SELECT f.* FROM public.get_users() f", dialect=DIALECT)
    binder = RelationBinder(statement, mapping)

    assert binder.symbol_for_alias("f", binder.scopes[id(statement)]).columns == ["first_name", "last_name"]
    assert h.holders[-1].transformed.statement.sql(dialect=DIALECT) == (
        "INSERT INTO public.target (first_name, last_name) "
        "SELECT m.first_name AS first_name, m.last_name AS last_name FROM public.users AS m"
    )
    assert h.paths == [
        ["column[public.users.first_name]", "column[public.target.first_name]"],
        ["column[public.users.last_name]", "column[public.target.last_name]"],
    ]


def test__row_source_columns_from_empty_table_ddl(holder):
    h = holder(sql="CREATE TABLE empty_source ();", dialect=DIALECT)
    mapping = h.holders[-1].original.object_mapping
    statement = parse_one("SELECT e.* FROM empty_source e", dialect=DIALECT)
    binder = RelationBinder(statement, mapping)

    assert binder.symbol_for_alias("e", binder.scopes[id(statement)]).columns == []
    assert h.paths == []


def test__row_source_columns_from_lateral_populate_record(holder):
    sql = """
    CREATE TABLE users (first_name TEXT, last_name TEXT);
    CREATE TABLE target (first_name TEXT, last_name TEXT);
    INSERT INTO target SELECT f.*
    FROM public.users u CROSS JOIN LATERAL jsonb_populate_record(NULL::public.users, to_jsonb(u)) f;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.holders[-1].transformed.statement.sql(dialect=DIALECT) == (
        "INSERT INTO public.target (first_name, last_name) "
        "SELECT f.first_name AS first_name, f.last_name AS last_name "
        "FROM public.users AS u CROSS JOIN LATERAL "
        "JSONB_POPULATE_RECORD(CAST(NULL AS public.users), TO_JSONB(u.*)) AS f(first_name, last_name)"
    )
    assert h.paths == [
        [*source, "function[JSONB_POPULATE_RECORD]", f"column[f.{name}]", f"column[public.target.{name}]"]
        for source in (["null[NULL]", "function[CAST]"], ["column[public.users.*]", "function[TO_JSONB]"])
        for _ in range(4)
        for name in ("first_name", "last_name")
    ]


@pytest.mark.parametrize(
    ("sql", "expected"),
    [
        ("SELECT j.* FROM (t JOIN u USING (a)) j", ["a", "x", "y"]),
        ("SELECT j.* FROM (t JOIN u ON t.a = u.a) j", None),
        ("SELECT j.* FROM (t JOIN u USING (a)) j(merged)", ["merged", "x", "y"]),
        ("SELECT j.* FROM e j", []),
        ("SELECT j.* FROM missing j", None),
        ("SELECT j.* FROM (SELECT 1 AS a, 2 AS a) j", None),
        ("SELECT j.* FROM (SELECT 1, 2 + 3) j", None),
        ("SELECT j.* FROM (SELECT 1, 2 + 3) j(x, y)", ["x", "y"]),
        ("SELECT j.* FROM (SELECT LOWER(x), a::text FROM t) j", ["lower", "a"]),
        ("SELECT j.* FROM (VALUES (1, 2)) j", ["column1", "column2"]),
        ("WITH c AS (SELECT * FROM t) SELECT j.* FROM c j", ["x", "a"]),
        ("SELECT j.* FROM t p, unnest(ARRAY[p]) j", ["x", "a"]),
        ("SELECT j.* FROM t p, unnest(ARRAY[p.*]) j", ["x", "a"]),
        ("SELECT j.* FROM unnest(ARRAY[1, 2]) j", ["j"]),
        ("SELECT j.* FROM unnest(ARRAY[1, 2]) WITH ORDINALITY j", ["j", "ordinality"]),
        ("SELECT j.* FROM LATERAL unnest(ARRAY[1]) WITH ORDINALITY j", ["j", "ordinality"]),
        ("SELECT j.* FROM LATERAL unnest(ARRAY[1]) WITH ORDINALITY j(a, n)", ["a", "n"]),
        ("SELECT j.* FROM unnest(ARRAY[1], ARRAY[2]) j", None),
        ("SELECT j.* FROM unnest(ARRAY[1], ARRAY[2]) j(a)", ["a", "unnest"]),
        ("SELECT j.* FROM generate_series(1, 2) j", ["j"]),
    ],
)
def test__row_resolve_source_columns(sql, expected):
    mapping = ObjectMapping(dialect=DIALECT)
    for name, columns in [("t", {"x": "TEXT", "a": "INT"}), ("u", {"y": "TEXT", "a": "INT"}), ("e", {})]:
        mapping.add_table(exp.table_(name, db="public"), columns)
    statement = parse_one(sql, dialect=DIALECT)
    original = statement.copy()

    binder = RelationBinder(statement, mapping)

    assert binder.symbol_for_alias("j", binder.scopes[id(statement)]).columns == expected
    assert statement == original


ROW_STAR_INSERT_SQL = """
    CREATE TABLE items (a INT, b TEXT);
    CREATE TABLE other (x INT, y TEXT);
    CREATE TABLE dest (result TEXT);
    INSERT INTO dest SELECT {expression} FROM items p CROSS JOIN other q;
"""


def test__row_whole_item_star_in_constructor(holder):
    h = holder(sql=ROW_STAR_INSERT_SQL.format(expression="ROW(p.*)"), dialect=DIALECT)

    assert h.holders[-1].transformed.statement.sql(dialect=DIALECT) == (
        "INSERT INTO public.dest (result) SELECT ROW(p.a, p.b) AS result "
        "FROM public.items AS p CROSS JOIN public.other AS q"
    )
    assert h.paths == [
        ["column[public.items.a]", "row[]", "column[public.dest.result]"],
        ["column[public.items.b]", "row[]", "column[public.dest.result]"],
    ]


def test__row_whole_item_stars_preserve_item_order(holder):
    h = holder(sql=ROW_STAR_INSERT_SQL.format(expression="ROW(7, ((p.*)), q.*, 8)"), dialect=DIALECT)

    assert h.holders[-1].transformed.statement.sql(dialect=DIALECT) == (
        "INSERT INTO public.dest (result) SELECT ROW(7, p.a, p.b, q.x, q.y, 8) AS result "
        "FROM public.items AS p CROSS JOIN public.other AS q"
    )
    assert h.paths == [
        ["literal[7]", "row[]", "column[public.dest.result]"],
        ["column[public.items.a]", "row[]", "column[public.dest.result]"],
        ["column[public.items.b]", "row[]", "column[public.dest.result]"],
        ["column[public.other.x]", "row[]", "column[public.dest.result]"],
        ["column[public.other.y]", "row[]", "column[public.dest.result]"],
        ["literal[8]", "row[]", "column[public.dest.result]"],
    ]


def test__row_whole_item_star_in_implicit_row(holder):
    h = holder(sql=ROW_STAR_INSERT_SQL.format(expression="(7, p.*)"), dialect=DIALECT)

    assert h.holders[-1].transformed.statement.sql(dialect=DIALECT) == (
        "INSERT INTO public.dest (result) SELECT ROW(7, p.a, p.b) AS result "
        "FROM public.items AS p CROSS JOIN public.other AS q"
    )
    assert h.paths == [
        ["literal[7]", "row[]", "column[public.dest.result]"],
        ["column[public.items.a]", "row[]", "column[public.dest.result]"],
        ["column[public.items.b]", "row[]", "column[public.dest.result]"],
    ]


def test__row_whole_item_star_in_nested_row(holder):
    h = holder(sql=ROW_STAR_INSERT_SQL.format(expression="ROW(ROW(p.*), 7)"), dialect=DIALECT)

    assert h.holders[-1].transformed.statement.sql(dialect=DIALECT) == (
        "INSERT INTO public.dest (result) SELECT ROW(ROW(p.a, p.b), 7) AS result "
        "FROM public.items AS p CROSS JOIN public.other AS q"
    )
    assert h.paths == [
        ["column[public.items.a]", "row[]", "row[]", "column[public.dest.result]"],
        ["column[public.items.b]", "row[]", "row[]", "column[public.dest.result]"],
        ["literal[7]", "row[]", "column[public.dest.result]"],
    ]


def test__row_whole_item_star_expands_relation_and_expression_stars(holder):
    h = holder(sql=ROW_STAR_INSERT_SQL.format(expression="ROW((p).*, p.*)"), dialect=DIALECT)

    assert h.holders[-1].transformed.statement.sql(dialect=DIALECT) == (
        "INSERT INTO public.dest (result) SELECT ROW(p.a, p.b, p.a, p.b) AS result "
        "FROM public.items AS p CROSS JOIN public.other AS q"
    )
    assert h.paths == [
        ["column[public.items.a]", "row[]", "column[public.dest.result]"],
        ["column[public.items.a]", "row[]", "column[public.dest.result]"],
        ["column[public.items.b]", "row[]", "column[public.dest.result]"],
        ["column[public.items.b]", "row[]", "column[public.dest.result]"],
    ]


def test__row_fields_of_scalar_subqueries_with_inner_relation_stars(holder):
    sql = """
    CREATE TABLE items (a INT, b TEXT);
    CREATE TABLE dest (a INT, b TEXT);
    INSERT INTO dest SELECT
        (SELECT ROW(s.*)::items FROM (SELECT p.* FROM items p LIMIT 1) s).a,
        (SELECT ROW(s.*)::items FROM (SELECT p.* FROM items p LIMIT 1) s).b;
    """
    h = holder(sql=sql, dialect=DIALECT)

    row_query = "(SELECT CAST(ROW(s.a, s.b) AS items) AS row FROM (SELECT p.a AS a, p.b AS b FROM public.items AS p LIMIT 1) AS s)"
    assert h.holders[-1].transformed.statement.sql(dialect=DIALECT) == (
        f"INSERT INTO public.dest (a, b) SELECT {row_query}.a AS a, {row_query}.b AS b"
    )
    assert h.paths == [
        ["column[public.items.a]", "column[s.a]", "column[public.dest.a]"],
        ["column[public.items.b]", "column[s.b]", "column[public.dest.b]"],
    ]


def test__row_fields_constructed_from_cte_star(holder):
    sql = """
    CREATE TABLE items (a INT, b TEXT);
    CREATE TABLE dest (a INT, b TEXT);
    INSERT INTO dest WITH c AS (SELECT p.* FROM items p)
    SELECT (ROW(c.*)::items).a, (ROW(c.*)::items).b FROM c;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.holders[-1].transformed.statement.sql(dialect=DIALECT) == (
        "INSERT INTO public.dest (a, b) WITH c AS (SELECT p.a AS a, p.b AS b FROM public.items AS p) "
        "SELECT c.a AS a, c.b AS b FROM c AS c"
    )
    assert h.paths == [
        ["column[public.items.a]", "column[c.a]", "column[public.dest.a]"],
        ["column[public.items.b]", "column[c.b]", "column[public.dest.b]"],
    ]


def test__row_fields_constructed_from_derived_table_star(holder):
    sql = """
    CREATE TABLE items (a INT, b TEXT);
    CREATE TABLE dest (a INT, b TEXT);
    INSERT INTO dest SELECT (ROW(s.*)::items).a, (ROW(s.*)::items).b FROM (SELECT p.* FROM items p) s;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.holders[-1].transformed.statement.sql(dialect=DIALECT) == (
        "INSERT INTO public.dest (a, b) SELECT p.a AS a, p.b AS b FROM public.items AS p"
    )
    assert h.paths == [
        ["column[public.items.a]", "column[public.dest.a]"],
        ["column[public.items.b]", "column[public.dest.b]"],
    ]


def test__row_expression_star_in_update(holder):
    sql = """
    CREATE TABLE items (a INT, b TEXT);
    CREATE TABLE dest (a INT, b TEXT);
    UPDATE dest SET (a, b) = ROW((s).*) FROM items s;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.holders[-1].transformed.statement.sql(dialect=DIALECT) == (
        "INSERT INTO public.dest (a, b) SELECT s.a AS a, s.b AS b FROM public.items AS s"
    )
    assert h.paths == [
        ["column[public.items.a]", "column[public.dest.a]"],
        ["column[public.items.b]", "column[public.dest.b]"],
    ]


def test__row_alias_without_star_remains_one_item(holder):
    h = holder(sql=ROW_STAR_INSERT_SQL.format(expression="ROW(p)"), dialect=DIALECT)

    assert h.holders[-1].transformed.statement.sql(dialect=DIALECT) == (
        "INSERT INTO public.dest (result) SELECT ROW(p) AS result FROM public.items AS p CROSS JOIN public.other AS q"
    )
    assert h.paths == [["column[public.items.*]", "row[]", "column[public.dest.result]"]]


def test__row_whole_item_star_in_update(holder):
    sql = """
    CREATE TABLE items (a INT, b TEXT);
    CREATE TABLE dest (a INT, b TEXT);
    UPDATE dest SET (a, b) = ROW(s.*) FROM items s;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.holders[-1].transformed.statement.sql(dialect=DIALECT) == (
        "INSERT INTO public.dest (a, b) SELECT s.a AS a, s.b AS b FROM public.items AS s"
    )
    assert h.paths == [
        ["column[public.items.a]", "column[public.dest.a]"],
        ["column[public.items.b]", "column[public.dest.b]"],
    ]


def test__row_whole_item_star_respects_source_scope(holder):
    sql = """
    CREATE TABLE items (a INT, b TEXT);
    CREATE TABLE other (x INT, y TEXT);
    CREATE TABLE dest (outer_row TEXT, inner_row TEXT);
    INSERT INTO dest SELECT (SELECT ROW(p.*)), (SELECT ROW(p.*) FROM other p) FROM items p;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.holders[-1].transformed.statement.sql(dialect=DIALECT) == (
        "INSERT INTO public.dest (outer_row, inner_row) SELECT ROW(p.a, p.b) AS outer_row, "
        "(SELECT ROW(p.x, p.y) AS _col_0 FROM public.other AS p) AS inner_row FROM public.items AS p"
    )
    assert h.paths == [
        ["column[public.items.a]", "row[]", "column[public.dest.outer_row]"],
        ["column[public.items.b]", "row[]", "column[public.dest.outer_row]"],
        ["column[public.other.x]", "row[]", "column[public.dest.inner_row]"],
        ["column[public.other.y]", "row[]", "column[public.dest.inner_row]"],
    ]


def test__row_whole_item_star_from_unnest(holder):
    sql = """
    CREATE TABLE dest (result TEXT);
    INSERT INTO dest SELECT ROW(f.*) FROM UNNEST(ARRAY[1, 2]) WITH ORDINALITY AS f;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.holders[-1].transformed.statement.sql(dialect=DIALECT) == (
        "INSERT INTO public.dest (result) SELECT ROW(f.f, f.ordinality) AS result "
        "FROM UNNEST(ARRAY[1, 2]) WITH ORDINALITY AS f(f, ordinality)"
    )
    assert h.paths == [
        ["literal[1]", "array[]", "function[UNNEST]", "column[f.f]", "row[]", "column[public.dest.result]"],
        ["literal[2]", "array[]", "function[UNNEST]", "column[f.f]", "row[]", "column[public.dest.result]"],
        ["series[]", "column[f.ordinality]", "row[]", "column[public.dest.result]"],
    ]


def test__row_whole_item_star_from_empty_source(holder):
    sql = """
    CREATE TABLE empty_source ();
    CREATE TABLE dest (a TEXT, b TEXT);
    INSERT INTO dest SELECT ROW(e.*), (e.*, 7) FROM empty_source e;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.holders[-1].transformed.statement.sql(dialect=DIALECT) == (
        "INSERT INTO public.dest (a, b) SELECT ROW() AS a, ROW(7) AS b FROM public.empty_source AS e"
    )
    assert h.paths == [
        ["row[]", "column[public.dest.a]"],
        ["literal[7]", "row[]", "column[public.dest.b]"],
    ]


def test__row_star_in_array_subquery(holder):
    sql = """
    CREATE TABLE items (a INT);
    CREATE TABLE dest (result INT[]);
    INSERT INTO dest SELECT ARRAY(SELECT p.* FROM items p);
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.holders[-1].transformed.statement.sql(dialect=DIALECT) == (
        "INSERT INTO public.dest (result) SELECT ARRAY(SELECT p.a AS a FROM public.items AS p) AS result"
    )
    assert h.paths == [["column[public.items.a]", "array[]", "column[public.dest.result]"]]


def test__row_default_aliases(holder):
    sql = f"""
    {COMMON_SQL}
    INSERT INTO dest (b, c)
    SELECT f2, f3 FROM (SELECT (ROW('Alice'::text, 25, 10.0)).*) t;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.holders[3].transformed.statement.sql(dialect=DIALECT) == (
        "INSERT INTO public.dest (b, c) SELECT t.f2 AS b, t.f3 AS c FROM (SELECT 25 AS f2, 10.0 AS f3) AS t"
    )
    assert h.paths == [
        ["literal[25]", "column[t.f2]", "column[public.dest.b]"],
        ["literal[10.0]", "column[t.f3]", "column[public.dest.c]"],
    ]


def test__row_default_aliases_star(holder):
    sql = f"""
    {COMMON_SQL}
    INSERT INTO dest (a, b, c)
    SELECT * FROM (SELECT (ROW(5, 25, 10.0)).*) t;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.holders[3].transformed.statement.sql(dialect=DIALECT) == (
        "INSERT INTO public.dest (a, b, c) "
        "SELECT t.f1 AS a, t.f2 AS b, t.f3 AS c FROM (SELECT 5 AS f1, 25 AS f2, 10.0 AS f3) AS t"
    )
    assert h.paths == [
        ["literal[5]", "column[t.f1]", "column[public.dest.a]"],
        ["literal[25]", "column[t.f2]", "column[public.dest.b]"],
        ["literal[10.0]", "column[t.f3]", "column[public.dest.c]"],
    ]


def test__row_composite_column(holder):
    sql = f"""
    {COMMON_SQL}
    CREATE TABLE dest2 (val my_type);
    INSERT INTO dest2 SELECT ROW(a, b, c)::my_type FROM t1;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.holders[4].transformed.statement.sql(dialect=DIALECT) == (
        "INSERT INTO public.dest2 (val) SELECT CAST(ROW(t1.a, t1.b, t1.c) AS my_type) AS val FROM public.t1 AS t1"
    )
    assert h.paths == [
        ["column[public.t1.a]", "row[]", "column[public.dest2.val:a]"],
        ["column[public.t1.b]", "row[]", "column[public.dest2.val:b]"],
        ["column[public.t1.c]", "row[]", "column[public.dest2.val:c]"],
    ]


def test__row_literal_values(holder):
    sql = f"""
    {COMMON_SQL}
    CREATE TABLE dest2 (val my_type);
    INSERT INTO dest2 VALUES (ROW(1, 'x', 2.0)::my_type), (ROW(3, 'y', 4.0)::my_type);
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.holders[4].transformed.statement.sql(dialect=DIALECT) == (
        "INSERT INTO public.dest2 (val) "
        "SELECT CAST(ROW(1, 'x', 2.0) AS my_type) AS val UNION ALL SELECT CAST(ROW(3, 'y', 4.0) AS my_type) AS val"
    )
    assert h.paths == [
        ["literal[1]", "row[]", "column[public.dest2.val:a]"],
        ['literal["x"]', "row[]", "column[public.dest2.val:b]"],
        ["literal[2.0]", "row[]", "column[public.dest2.val:c]"],
        ["literal[3]", "row[]", "column[public.dest2.val:a]"],
        ['literal["y"]', "row[]", "column[public.dest2.val:b]"],
        ["literal[4.0]", "row[]", "column[public.dest2.val:c]"],
    ]


def test__row_udf_argument(holder):
    sql = f"""
    {COMMON_SQL}
    INSERT INTO dest SELECT (ROW(a, b, c)::my_type).a FROM t1;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.holders[3].transformed.statement.sql(dialect=DIALECT) == (
        "INSERT INTO public.dest (a) SELECT t1.a AS a FROM public.t1 AS t1"
    )
    assert h.paths == [
        ["column[public.t1.a]", "column[public.dest.a]"],
    ]


def test__row_array_agg(holder):
    sql = f"""
    {COMMON_SQL}
    CREATE TABLE dest3 (val my_type[]);
    INSERT INTO dest3 SELECT array_agg(ROW(a, b, c)::my_type) FROM t1;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.holders[4].transformed.statement.sql(dialect=DIALECT) == (
        "INSERT INTO public.dest3 (val) "
        "SELECT ARRAY_AGG(CAST(ROW(t1.a, t1.b, t1.c) AS my_type)) AS val FROM public.t1 AS t1"
    )
    assert h.paths == [
        ["column[public.t1.a]", "row[]", "function[ARRAY_AGG]", "column[public.dest3.val]"],
        ["column[public.t1.b]", "row[]", "function[ARRAY_AGG]", "column[public.dest3.val]"],
        ["column[public.t1.c]", "row[]", "function[ARRAY_AGG]", "column[public.dest3.val]"],
    ]


def test__row_jsonb(holder):
    sql = f"""
    {COMMON_SQL}
    CREATE TABLE dest4 (val JSONB);
    INSERT INTO dest4 SELECT jsonb_build_object('data', ROW(a, b, c)::my_type) FROM t1;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.holders[4].transformed.statement.sql(dialect=DIALECT) == (
        "INSERT INTO public.dest4 (val) "
        "SELECT JSONB_BUILD_OBJECT('data', CAST(ROW(t1.a, t1.b, t1.c) AS my_type)) AS val FROM public.t1 AS t1"
    )
    assert h.paths == [
        ['literal["data"]', "function[JSONB_BUILD_OBJECT]", "column[public.dest4.val]"],
        [
            "column[public.t1.a]",
            "row[]",
            "function[JSONB_BUILD_OBJECT]",
            "column[public.dest4.val]",
        ],
        [
            "column[public.t1.b]",
            "row[]",
            "function[JSONB_BUILD_OBJECT]",
            "column[public.dest4.val]",
        ],
        [
            "column[public.t1.c]",
            "row[]",
            "function[JSONB_BUILD_OBJECT]",
            "column[public.dest4.val]",
        ],
    ]


def test__row_nested_row(holder):
    sql = f"""
    {COMMON_SQL}
    CREATE TYPE outer_type AS (inner_val my_type, label TEXT);
    CREATE TABLE dest5 (val outer_type);
    INSERT INTO dest5 SELECT ROW(ROW(a, b, c)::my_type, chr(39))::outer_type FROM t1;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.holders[5].transformed.statement.sql(dialect=DIALECT) == (
        "INSERT INTO public.dest5 (val) "
        "SELECT CAST(ROW(CAST(ROW(t1.a, t1.b, t1.c) AS my_type), CHR(39)) AS outer_type) AS val "
        "FROM public.t1 AS t1"
    )
    assert h.paths == [
        ["column[public.t1.a]", "row[]", "row[]", "column[public.dest5.val:inner_val.a]"],
        ["column[public.t1.b]", "row[]", "row[]", "column[public.dest5.val:inner_val.b]"],
        ["column[public.t1.c]", "row[]", "row[]", "column[public.dest5.val:inner_val.c]"],
        ["literal[39]", "function[CHR]", "row[]", "column[public.dest5.val:label]"],
    ]


# TODO: bug in the aliasing
def test__row_scalar_subquery(holder):
    sql = f"""
    {COMMON_SQL}
    CREATE TABLE dest2 (val my_type);
    INSERT INTO dest2 SELECT ROW((SELECT max(a) FROM t1), b, c)::my_type FROM t1;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.holders[4].transformed.statement.sql(dialect=DIALECT) == (
        "INSERT INTO public.dest2 (val) "
        "SELECT CAST(ROW((SELECT MAX(t1.a) AS _col_0 FROM public.t1 AS t1), t1.b, t1.c) AS my_type) AS val "
        "FROM public.t1 AS t1"
    )
    assert h.paths == [
        ["column[public.t1.a]", "function[MAX]", "row[]", "column[public.dest2.val:a]"],
        ["column[public.t1.b]", "row[]", "column[public.dest2.val:b]"],
        ["column[public.t1.c]", "row[]", "column[public.dest2.val:c]"],
    ]


def test__row_access_single_field(holder):
    sql = f"""
    {COMMON_SQL}
    INSERT INTO dest SELECT (ROW(a, b, c)::my_type).a FROM t1;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.holders[3].transformed.statement.sql(dialect=DIALECT) == (
        "INSERT INTO public.dest (a) SELECT t1.a AS a FROM public.t1 AS t1"
    )
    assert h.paths == [
        ["column[public.t1.a]", "column[public.dest.a]"],
    ]


def test__row_access_multiple_fields(holder):
    sql = f"""
    {COMMON_SQL}
    INSERT INTO dest SELECT (ROW(a, b, c)::my_type).a, (ROW(a, b, c)::my_type).b FROM t1;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.holders[3].transformed.statement.sql(dialect=DIALECT) == (
        "INSERT INTO public.dest (a, b) SELECT t1.a AS a, t1.b AS b FROM public.t1 AS t1"
    )
    assert h.paths == [
        ["column[public.t1.a]", "column[public.dest.a]"],
        ["column[public.t1.b]", "column[public.dest.b]"],
    ]


def test__row_access_wildcard_expansion(holder):
    sql = f"""
    {COMMON_SQL}
    INSERT INTO dest SELECT (ROW(a, b, c)::my_type).* FROM t1;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.holders[3].transformed.statement.sql(dialect=DIALECT) == (
        "INSERT INTO public.dest (a, b, c) SELECT t1.a AS a, t1.b AS b, t1.c AS c FROM public.t1 AS t1"
    )
    assert h.paths == [
        ["column[public.t1.a]", "column[public.dest.a]"],
        ["column[public.t1.b]", "column[public.dest.b]"],
        ["column[public.t1.c]", "column[public.dest.c]"],
    ]


def test__row_access_case_when(holder):
    sql = f"""
    {COMMON_SQL}
    INSERT INTO dest
    SELECT (CASE WHEN a > 2
                 THEN ROW(a, b, c)::my_type
                 ELSE ROW(0, 'default', 0.0)::my_type
            END).a
    FROM t1;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.holders[3].transformed.statement.sql(dialect=DIALECT) == (
        "INSERT INTO public.dest (a) SELECT CASE WHEN t1.a > 2 THEN t1.a ELSE 0 END AS a FROM public.t1 AS t1"
    )
    assert h.paths == [
        ["literal[0]", "column[public.dest.a]"],
        ["column[public.t1.a]", "column[public.dest.a]"],
    ]


def test__row_access_cte(holder):
    sql = f"""
    {COMMON_SQL}
    INSERT INTO dest
    WITH cte AS (SELECT ROW(a, b, c)::my_type AS r FROM t1)
    SELECT (r).a, (r).b, (r).c FROM cte;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.holders[3].transformed.statement.sql(dialect=DIALECT) == (
        "INSERT INTO public.dest (a, b, c) "
        "WITH cte AS (SELECT t1.a AS a, t1.b AS b, t1.c AS c FROM public.t1 AS t1) "
        "SELECT cte.a AS a, cte.b AS b, cte.c AS c FROM cte AS cte"
    )
    assert h.paths == [
        ["column[public.t1.a]", "column[cte.a]", "column[public.dest.a]"],
        ["column[public.t1.b]", "column[cte.b]", "column[public.dest.b]"],
        ["column[public.t1.c]", "column[cte.c]", "column[public.dest.c]"],
    ]


def test__row_access_lateral(holder):
    sql = f"""
    {COMMON_SQL}
    INSERT INTO dest
    SELECT (r).a, (r).b, (r).c
    FROM t1, LATERAL (SELECT ROW(a, b, c)::my_type AS r) AS sub;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.holders[3].transformed.statement.sql(dialect=DIALECT) == (
        "INSERT INTO public.dest (a, b, c) "
        "SELECT sub.a AS a, sub.b AS b, sub.c AS c "
        "FROM public.t1 AS t1, LATERAL (SELECT t1.a AS a, t1.b AS b, t1.c AS c) AS sub"
    )
    assert h.paths == [
        ["column[public.t1.a]", "column[sub.a]", "column[public.dest.a]"],
        ["column[public.t1.b]", "column[sub.b]", "column[public.dest.b]"],
        ["column[public.t1.c]", "column[sub.c]", "column[public.dest.c]"],
    ]


def test__row_access_lateral_over_derived_row_cast_from_udf(holder):
    sql = """
    CREATE TABLE users (first_name TEXT, last_name TEXT);
    CREATE TABLE target (first_name TEXT, last_name TEXT);
    CREATE TYPE person AS (first_name TEXT, last_name TEXT);
    CREATE FUNCTION get_users() RETURNS person AS $$ SELECT m.* FROM users m LIMIT 1 $$ LANGUAGE SQL;
    INSERT INTO public.target (first_name, last_name)
    SELECT s.first_name, s.last_name FROM (SELECT ROW(g.*)::person AS r FROM get_users() g) x CROSS JOIN LATERAL (SELECT (x.r).*) s;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.holders[-1].transformed.statement.sql(dialect=DIALECT) == (
        "INSERT INTO public.target (first_name, last_name) "
        "SELECT s.first_name AS first_name, s.last_name AS last_name "
        "FROM (SELECT m.first_name AS first_name, m.last_name AS last_name FROM public.users AS m LIMIT 1) AS g "
        "CROSS JOIN LATERAL (SELECT g.first_name AS first_name, g.last_name AS last_name) AS s"
    )
    assert h.paths == [
        [
            "column[public.users.first_name]",
            "column[g.first_name]",
            "column[s.first_name]",
            "column[public.target.first_name]",
        ],
        ["column[public.users.first_name]", "column[s.first_name]", "column[public.target.first_name]"],
        [
            "column[public.users.last_name]",
            "column[g.last_name]",
            "column[s.last_name]",
            "column[public.target.last_name]",
        ],
        ["column[public.users.last_name]", "column[s.last_name]", "column[public.target.last_name]"],
    ]


def test__row_access_comma_lateral_whole_row_of_function_alias(holder):
    sql = """
    CREATE TABLE users (first_name TEXT, last_name TEXT);
    CREATE TABLE target (first_name TEXT, last_name TEXT);
    CREATE FUNCTION get_user() RETURNS users AS $$ SELECT m.* FROM users m LIMIT 1 $$ LANGUAGE SQL;
    INSERT INTO public.target (first_name, last_name) SELECT s.* FROM get_user() g, LATERAL (SELECT (g).*) s;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.holders[-1].transformed.statement.sql(dialect=DIALECT) == (
        "INSERT INTO public.target (first_name, last_name) "
        "SELECT s.first_name AS first_name, s.last_name AS last_name "
        "FROM (SELECT m.first_name AS first_name, m.last_name AS last_name FROM public.users AS m LIMIT 1) AS g, "
        "LATERAL (SELECT g.first_name AS first_name, g.last_name AS last_name) AS s"
    )
    assert h.paths == [
        [
            "column[public.users.first_name]",
            "column[g.first_name]",
            "column[s.first_name]",
            "column[public.target.first_name]",
        ],
        ["column[public.users.first_name]", "column[s.first_name]", "column[public.target.first_name]"],
        [
            "column[public.users.last_name]",
            "column[g.last_name]",
            "column[s.last_name]",
            "column[public.target.last_name]",
        ],
        ["column[public.users.last_name]", "column[s.last_name]", "column[public.target.last_name]"],
    ]


def test__row_access_lateral_star_over_row_cast_from_column_pair(holder):
    sql = """
    CREATE TABLE users (first_name TEXT, last_name TEXT);
    CREATE TABLE target (first_name TEXT, last_name TEXT);
    CREATE TYPE person AS (first_name TEXT, last_name TEXT);
    INSERT INTO public.target (first_name, last_name)
    SELECT (s.r).* FROM public.users u CROSS JOIN LATERAL (SELECT ROW(u.first_name, u.last_name)::person AS r) s;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.holders[-1].transformed.statement.sql(dialect=DIALECT) == (
        "INSERT INTO public.target (first_name, last_name) "
        "SELECT s.first_name AS first_name, s.last_name AS last_name "
        "FROM public.users AS u CROSS JOIN LATERAL (SELECT u.first_name AS first_name, u.last_name AS last_name) AS s"
    )
    assert h.paths == [
        ["column[public.users.first_name]", "column[s.first_name]", "column[public.target.first_name]"],
        ["column[public.users.last_name]", "column[s.last_name]", "column[public.target.last_name]"],
    ]


def test__row_access_star_over_row_cast_in_cte_from_udf(holder):
    sql = """
    CREATE TABLE users (first_name TEXT, last_name TEXT);
    CREATE TABLE target (first_name TEXT, last_name TEXT);
    CREATE TYPE person AS (first_name TEXT, last_name TEXT);
    CREATE FUNCTION get_users() RETURNS person AS $$ SELECT m.* FROM users m LIMIT 1 $$ LANGUAGE SQL;
    INSERT INTO public.target (first_name, last_name)
    WITH c AS (SELECT ROW(g.*)::person AS r FROM get_users() g) SELECT (c.r).* FROM c;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.holders[-1].transformed.statement.sql(dialect=DIALECT) == (
        "INSERT INTO public.target (first_name, last_name) "
        "WITH c AS (SELECT g.first_name AS first_name, g.last_name AS last_name "
        "FROM (SELECT m.first_name AS first_name, m.last_name AS last_name FROM public.users AS m LIMIT 1) AS g) "
        "SELECT c.first_name AS first_name, c.last_name AS last_name FROM c AS c"
    )
    assert h.paths == [
        [
            "column[public.users.first_name]",
            "column[g.first_name]",
            "column[c.first_name]",
            "column[public.target.first_name]",
        ],
        [
            "column[public.users.last_name]",
            "column[g.last_name]",
            "column[c.last_name]",
            "column[public.target.last_name]",
        ],
    ]


def test__row_cast_alias_to_composite_column(holder):
    sql = f"""
    {COMMON_SQL}
    CREATE TABLE dr (r my_type);
    INSERT INTO dr SELECT ROW(a, b, c)::my_type AS r FROM t1;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.holders[4].transformed.statement.sql(dialect=DIALECT) == (
        "INSERT INTO public.dr (r) SELECT CAST(ROW(t1.a, t1.b, t1.c) AS my_type) AS r FROM public.t1 AS t1"
    )
    assert h.paths == [
        ["column[public.t1.a]", "row[]", "column[public.dr.r:a]"],
        ["column[public.t1.b]", "row[]", "column[public.dr.r:b]"],
        ["column[public.t1.c]", "row[]", "column[public.dr.r:c]"],
    ]


def test__row_cast_alias_whole_record_from_cte(holder):
    sql = f"""
    {COMMON_SQL}
    CREATE TABLE dr (r my_type);
    INSERT INTO dr WITH cte AS (SELECT ROW(a, b, c)::my_type AS r FROM t1) SELECT r FROM cte;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.holders[4].transformed.statement.sql(dialect=DIALECT) == (
        "INSERT INTO public.dr (r) "
        "WITH cte AS (SELECT CAST(ROW(t1.a, t1.b, t1.c) AS my_type) AS r FROM public.t1 AS t1) "
        "SELECT cte.r AS r FROM cte AS cte"
    )
    assert h.paths == [
        ["column[public.t1.a]", "row[]", "column[cte.r]", "column[public.dr.r:a]"],
        ["column[public.t1.b]", "row[]", "column[cte.r]", "column[public.dr.r:b]"],
        ["column[public.t1.c]", "row[]", "column[cte.r]", "column[public.dr.r:c]"],
    ]


def test__row_cast_alias_whole_record_in_function(holder):
    sql = f"""
    {COMMON_SQL}
    CREATE TABLE dj (j JSONB);
    INSERT INTO dj WITH cte AS (SELECT ROW(a, b, c)::my_type AS r FROM t1) SELECT to_jsonb(r) FROM cte;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.holders[4].transformed.statement.sql(dialect=DIALECT) == (
        "INSERT INTO public.dj (j) "
        "WITH cte AS (SELECT CAST(ROW(t1.a, t1.b, t1.c) AS my_type) AS r FROM public.t1 AS t1) "
        "SELECT TO_JSONB(cte.r) AS j FROM cte AS cte"
    )
    assert h.paths == [
        ["column[public.t1.a]", "row[]", "column[cte.r]", "function[TO_JSONB]", "column[public.dj.j]"],
        ["column[public.t1.b]", "row[]", "column[cte.r]", "function[TO_JSONB]", "column[public.dj.j]"],
        ["column[public.t1.c]", "row[]", "column[cte.r]", "function[TO_JSONB]", "column[public.dj.j]"],
    ]


def test__row_cast_alias_whole_record_from_subquery(holder):
    sql = f"""
    {COMMON_SQL}
    CREATE TABLE dr (r my_type);
    INSERT INTO dr SELECT r FROM (SELECT ROW(a, b, c)::my_type AS r FROM t1) s;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.holders[4].transformed.statement.sql(dialect=DIALECT) == (
        "INSERT INTO public.dr (r) "
        "SELECT s.r AS r FROM (SELECT CAST(ROW(t1.a, t1.b, t1.c) AS my_type) AS r FROM public.t1 AS t1) AS s"
    )
    assert h.paths == [
        ["column[public.t1.a]", "row[]", "column[s.r]", "column[public.dr.r:a]"],
        ["column[public.t1.b]", "row[]", "column[s.r]", "column[public.dr.r:b]"],
        ["column[public.t1.c]", "row[]", "column[s.r]", "column[public.dr.r:c]"],
    ]


def test__row_cast_alias_mixed_whole_record_and_field_access(holder):
    sql = f"""
    {COMMON_SQL}
    CREATE TABLE dr (r my_type, a INT);
    INSERT INTO dr WITH cte AS (SELECT ROW(a, b, c)::my_type AS r FROM t1) SELECT r, (r).a FROM cte;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.holders[4].transformed.statement.sql(dialect=DIALECT) == (
        "INSERT INTO public.dr (r, a) "
        "WITH cte AS (SELECT CAST(ROW(t1.a, t1.b, t1.c) AS my_type) AS r FROM public.t1 AS t1) "
        "SELECT cte.r AS r, (cte.r).a AS a FROM cte AS cte"
    )
    assert h.paths == [
        ["column[public.t1.a]", "row[]", "column[cte.r]", "column[public.dr.a]"],
        ["column[public.t1.a]", "row[]", "column[cte.r]", "column[public.dr.r:a]"],
        ["column[public.t1.b]", "row[]", "column[cte.r]", "column[public.dr.r:b]"],
        ["column[public.t1.c]", "row[]", "column[cte.r]", "column[public.dr.r:c]"],
    ]


# def test__row_unnest_array(holder):
#     sql = f"""
#     {COMMON_SQL}
#     INSERT INTO dest
#     SELECT (u).a, (u).b, (u).c
#     FROM unnest(ARRAY(SELECT ROW(a, b, c)::my_type FROM t1)) AS u;
#     """
#     h = holder(sql=sql, dialect=DIALECT)
#
#     assert h.holders[3].transformed.statement.sql(dialect=DIALECT) == (
#         "INSERT INTO public.dest (a, b, c) SELECT u.a AS a, u.b AS b, u.c AS c FROM UNNEST(ARRAY(SELECT CAST(ROW(t1.a, t1.b, t1.c) AS my_type) AS row FROM public.t1 AS t1)) AS u"
#     )
#     # TODO: fix this - SELECT is embedded inside the ARRAY as a literal
#     assert h.paths == []
#     # assert h.paths == [
#     #     "column[t1.a]", "function[unnest]", "column[u.a]", "function[dest.a]",
#     #     "column[t1.b]", "function[unnest]", "column[u.b]", "function[dest.b]",
#     #     "column[t1.c]", "function[unnest]", "column[u.c]", "function[dest.c]"
#     # ]


def test__row_update_set_row(holder):
    sql = f"""
    {COMMON_SQL}
    UPDATE t1 SET (a, b) = ROW(a * 10, b || '!');
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.holders[3].transformed.statement.sql() == (
        "INSERT INTO public.t1 (a, b) SELECT t1.a * 10 AS a, t1.b || '!' AS b FROM public.t1 AS t1"
    )
    assert h.paths == [
        ["literal[10]", "function[MUL]", "column[public.t1.a]", "function[MUL]"],
        ['literal["!"]', "function[DPIPE]", "column[public.t1.b]", "function[DPIPE]"],
        ["column[public.t1.a]", "function[MUL]", "column[public.t1.a]"],
        ["column[public.t1.b]", "function[DPIPE]", "column[public.t1.b]"],
    ]


def test__row_cast_field_converts_literal(holder):
    sql = f"""
    {COMMON_SQL}
    CREATE TABLE d1 (a INT);
    INSERT INTO d1 SELECT (ROW(1.5, 'x', 2.0)::my_type).a FROM t1;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.holders[-1].transformed.statement.sql(dialect=DIALECT) == (
        "INSERT INTO public.d1 (a) SELECT CAST(1.5 AS INT) AS a FROM public.t1 AS t1"
    )
    assert h.paths == [["literal[1.5]", "function[CAST]", "column[public.d1.a]"]]


def test__row_cast_field_converts_mismatched_column(holder):
    sql = f"""
    {COMMON_SQL}
    CREATE TABLE d1 (a INT);
    INSERT INTO d1 SELECT (ROW(t1.c, t1.b, t1.a)::my_type).a FROM t1;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.holders[-1].transformed.statement.sql(dialect=DIALECT) == (
        "INSERT INTO public.d1 (a) SELECT CAST(t1.c AS INT) AS a FROM public.t1 AS t1"
    )
    assert h.paths == [["column[public.t1.c]", "function[CAST]", "column[public.d1.a]"]]


def test__row_cast_field_keeps_matching_column(holder):
    sql = f"""
    {COMMON_SQL}
    CREATE TABLE d1 (a INT);
    INSERT INTO d1 SELECT (ROW(t1.a, t1.b, t1.c)::my_type).a FROM t1;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.holders[-1].transformed.statement.sql(dialect=DIALECT) == (
        "INSERT INTO public.d1 (a) SELECT t1.a AS a FROM public.t1 AS t1"
    )
    assert h.paths == [["column[public.t1.a]", "column[public.d1.a]"]]


def test__row_cast_star_converts_literals(holder):
    sql = f"""
    {COMMON_SQL}
    INSERT INTO dest SELECT (ROW(1.5, 2, 3)::my_type).* FROM t1;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.holders[-1].transformed.statement.sql(dialect=DIALECT) == (
        "INSERT INTO public.dest (a, b, c) SELECT CAST(1.5 AS INT) AS a, CAST(2 AS TEXT) AS b, "
        "CAST(3 AS DOUBLE PRECISION) AS c FROM public.t1 AS t1"
    )
    assert h.paths == [
        ["literal[1.5]", "function[CAST]", "column[public.dest.a]"],
        ["literal[2]", "function[CAST]", "column[public.dest.b]"],
        ["literal[3]", "function[CAST]", "column[public.dest.c]"],
    ]


def test__row_cast_field_converts_in_case_branch(holder):
    sql = f"""
    {COMMON_SQL}
    CREATE TABLE d1 (a INT);
    INSERT INTO d1
    SELECT (CASE WHEN a > 2 THEN ROW(1.5, b, c)::my_type ELSE ROW(a, b, c)::my_type END).a FROM t1;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.holders[-1].transformed.statement.sql(dialect=DIALECT) == (
        "INSERT INTO public.d1 (a) SELECT CASE WHEN t1.a > 2 THEN CAST(1.5 AS INT) ELSE t1.a END AS a "
        "FROM public.t1 AS t1"
    )
    assert h.paths == [
        ["column[public.t1.a]", "column[public.d1.a]"],
        ["literal[1.5]", "function[CAST]", "column[public.d1.a]"],
    ]


def test__row_cast_star_function_union_all(holder):
    sql = """
    CREATE TABLE users (first_name TEXT, last_name TEXT);
    CREATE TABLE target (first_name TEXT, last_name TEXT);
    CREATE TYPE person AS (first_name TEXT, last_name TEXT);
    CREATE FUNCTION get_users() RETURNS person AS $$ SELECT m.* FROM users m LIMIT 1 $$ LANGUAGE SQL;
    INSERT INTO target (first_name, last_name)
    SELECT (v.r).* FROM (
        SELECT ROW(g.*)::person AS r FROM get_users() g
        UNION ALL
        SELECT ROW(u.*)::person FROM public.users u
    ) v;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.holders[-1].transformed.statement.sql(dialect=DIALECT) == (
        "INSERT INTO public.target (first_name, last_name) "
        "SELECT (v.r).first_name AS first_name, (v.r).last_name AS last_name FROM ("
        "SELECT CAST(ROW(g.first_name, g.last_name) AS person) AS r "
        "FROM (SELECT m.first_name AS first_name, m.last_name AS last_name FROM public.users AS m LIMIT 1) AS g "
        "UNION ALL "
        "SELECT CAST(ROW(u.first_name, u.last_name) AS person) AS row FROM public.users AS u) AS v"
    )
    assert h.paths == [
        [
            "column[public.users.first_name]",
            "column[g.first_name]",
            "row[]",
            "column[v.r]",
            "column[public.target.first_name]",
        ],
        ["column[public.users.first_name]", "row[]", "column[v.r]", "column[public.target.first_name]"],
        [
            "column[public.users.last_name]",
            "column[g.last_name]",
            "row[]",
            "column[v.r]",
            "column[public.target.last_name]",
        ],
        ["column[public.users.last_name]", "row[]", "column[v.r]", "column[public.target.last_name]"],
    ]


def test__row_cast_star_column_alias_derived_table_expands_fields(holder):
    sql = """
    CREATE TABLE users (first_name TEXT, last_name TEXT);
    CREATE TABLE target (first_name TEXT, last_name TEXT);
    CREATE TYPE person AS (first_name TEXT, last_name TEXT);
    CREATE FUNCTION get_users() RETURNS person AS $$ SELECT m.* FROM users m LIMIT 1 $$ LANGUAGE SQL;
    INSERT INTO target (first_name, last_name)
    SELECT (r).* FROM (SELECT ROW(g.*)::person r FROM get_users() g) q(r);
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.holders[-1].transformed.statement.sql(dialect=DIALECT) == (
        "INSERT INTO public.target (first_name, last_name) "
        "SELECT g.first_name AS first_name, g.last_name AS last_name FROM ("
        "SELECT m.first_name AS first_name, m.last_name AS last_name FROM public.users AS m LIMIT 1) AS g"
    )
    assert h.paths == [
        [
            "column[public.users.first_name]",
            "column[g.first_name]",
            "column[public.target.first_name]",
        ],
        [
            "column[public.users.last_name]",
            "column[g.last_name]",
            "column[public.target.last_name]",
        ],
    ]


def test__row_nested_into_composite_leaves(holder):
    sql = """
    CREATE TYPE "user" AS (x text, y text);
    CREATE TYPE val AS (p text, q "user");
    CREATE TABLE dest (v val);
    INSERT INTO dest (v) SELECT ROW('a', ROW('b', 'c'))::val;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.holders[-1].transformed.statement.sql(dialect=DIALECT) == (
        "INSERT INTO public.dest (v) SELECT CAST(ROW('a', ROW('b', 'c')) AS val) AS v"
    )
    assert h.paths == [
        ['literal["a"]', "row[]", "column[public.dest.v:p]"],
        ['literal["b"]', "row[]", "row[]", "column[public.dest.v:q.x]"],
        ['literal["c"]', "row[]", "row[]", "column[public.dest.v:q.y]"],
    ]


def test__row_composite_column_copy_same_type(holder):
    sql = """
    CREATE TYPE pair AS (x INT, y TEXT);
    CREATE TABLE s (v pair);
    CREATE TABLE d (v pair);
    INSERT INTO d (v) SELECT v FROM s;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert (
        h.holders[-1].transformed.statement.sql(dialect=DIALECT)
        == "INSERT INTO public.d (v) SELECT s.v AS v FROM public.s AS s"
    )
    assert h.paths == [
        ["column[public.s.v:x]", "column[public.d.v:x]"],
        ["column[public.s.v:y]", "column[public.d.v:y]"],
    ]


def test__row_composite_field_access(holder):
    sql = """
    CREATE TYPE "user" AS (x text, y text);
    CREATE TYPE val AS (p text, q "user");
    CREATE TABLE s (v val);
    CREATE TABLE d (u "user");
    INSERT INTO d (u) SELECT (v).q FROM s;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert (
        h.holders[-1].transformed.statement.sql(dialect=DIALECT)
        == "INSERT INTO public.d (u) SELECT (s.v).q AS u FROM public.s AS s"
    )
    assert h.paths == [
        ["column[public.s.v:q.x]", "column[public.d.u:x]"],
        ["column[public.s.v:q.y]", "column[public.d.u:y]"],
    ]


def test__row_to_jsonb_many_to_one(holder):
    sql = """
    CREATE TABLE s (a INT, b TEXT);
    CREATE TABLE d (j JSONB);
    INSERT INTO d (j) SELECT to_jsonb(ROW(a, b)) FROM s;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.holders[-1].transformed.statement.sql(dialect=DIALECT) == (
        "INSERT INTO public.d (j) SELECT TO_JSONB(ROW(s.a, s.b)) AS j FROM public.s AS s"
    )
    assert h.paths == [
        ["column[public.s.a]", "row[]", "function[TO_JSONB]", "column[public.d.j]"],
        ["column[public.s.b]", "row[]", "function[TO_JSONB]", "column[public.d.j]"],
    ]


def test__row_anonymous_record(holder):
    sql = """
    CREATE TABLE s (a INT, b TEXT);
    CREATE TABLE d (x INT);
    INSERT INTO d (x) WITH c AS (SELECT ROW(a, b) AS r FROM s) SELECT (r).f1 FROM c;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.holders[-1].transformed.statement.sql(dialect=DIALECT) == (
        "INSERT INTO public.d (x) WITH c AS (SELECT ROW(s.a, s.b) AS r FROM public.s AS s) SELECT (c.r).f1 AS x FROM c AS c"
    )
    assert h.paths == [["column[public.s.a]", "row[]", "column[c.r]", "column[public.d.x]"]]
    assert h.nodes_full == [
        "row[type=record position=[query_depth=1 query_width=0 statement=2 select=0]]",
        "column[name=r type=UNKNOWN properties=[kind=cte table=c] position=[statement=2]]",
        "column[name=x type=INT properties=[kind=table table=d schema=public]]",
        "column[name=a type=INT properties=[kind=table table=s schema=public]]",
        "column[name=b type=TEXT properties=[kind=table table=s schema=public]]",
    ]


def test__row_case_branches(holder):
    sql = """
    CREATE TYPE val AS (p INT, q INT);
    CREATE TABLE s (flag BOOLEAN, a INT, b INT, c INT, d INT);
    CREATE TABLE dest (v val);
    INSERT INTO dest (v) SELECT CASE WHEN flag THEN ROW(a, b)::val ELSE ROW(c, d)::val END FROM s;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.holders[-1].transformed.statement.sql(dialect=DIALECT) == (
        "INSERT INTO public.dest (v) SELECT CASE WHEN s.flag THEN CAST(ROW(s.a, s.b) AS val) "
        "ELSE CAST(ROW(s.c, s.d) AS val) END AS v FROM public.s AS s"
    )
    assert sorted(h.paths) == [
        ["column[public.s.a]", "row[]", "column[public.dest.v:p]"],
        ["column[public.s.b]", "row[]", "column[public.dest.v:q]"],
        ["column[public.s.c]", "row[]", "column[public.dest.v:p]"],
        ["column[public.s.d]", "row[]", "column[public.dest.v:q]"],
    ]


ROW_CAST_DERIVED_SETUP = """
CREATE TYPE t AS (x INT, y TEXT);
CREATE TABLE src (a NUMERIC);
CREATE TABLE dest (x INT, y TEXT);
"""


# TODO: a cast between different types should be 'TRANSFORM' rather than 'DIRECT'
def test__row_cast_derived_table_field_casts_to_field_type(holder):
    sql = ROW_CAST_DERIVED_SETUP + """
    INSERT INTO dest (x) SELECT (s.r).x FROM (SELECT ROW(1.5, 'a')::t AS r) s;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.holders[-1].transformed.statement.sql(dialect=DIALECT) == (
        "INSERT INTO public.dest (x) SELECT s.x AS x FROM (SELECT CAST(1.5 AS INT) AS x) AS s"
    )
    assert h.paths == [["literal[1.5]", "function[CAST]", "column[s.x]", "column[public.dest.x]"]]


def test__row_cast_derived_table_column_casts_to_field_type(holder):
    sql = ROW_CAST_DERIVED_SETUP + """
    INSERT INTO dest (x) SELECT (s.r).x FROM (SELECT ROW(a, 'a')::t AS r FROM src) s;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.holders[-1].transformed.statement.sql(dialect=DIALECT) == (
        "INSERT INTO public.dest (x) SELECT CAST(src.a AS INT) AS x FROM public.src AS src"
    )
    assert h.paths == [["column[public.src.a]", "function[CAST]", "column[public.dest.x]"]]


ROW_CAST_COLLISION_SETUP = """
CREATE TYPE t AS (x INT, y TEXT);
CREATE TABLE t1 (a INT, b TEXT);
CREATE TABLE t2 (a INT, b TEXT);
CREATE TABLE dest (x INT, y INT);
"""


def test__row_cast_same_alias_column_in_two_derived_tables(holder):
    sql = ROW_CAST_COLLISION_SETUP + """
    INSERT INTO dest (x, y)
    SELECT (s.r).x, (u.r).x
    FROM (SELECT ROW(t1.a, t1.b)::t AS r FROM t1) s, (SELECT ROW(t2.a + 1, t2.b)::t AS r FROM t2) u;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.holders[-1].transformed.statement.sql(dialect=DIALECT) == (
        "INSERT INTO public.dest (x, y) SELECT t1.a AS x, t2.a + 1 AS y FROM public.t1 AS t1, public.t2 AS t2"
    )
    assert h.paths == [
        ["column[public.t1.a]", "column[public.dest.x]"],
        ["column[public.t2.a]", "function[ADD]", "column[public.dest.y]"],
        ["literal[1]", "function[ADD]", "column[public.dest.y]"],
    ]


def test__row_cast_same_alias_column_in_a_derived_table_that_is_not_a_row(holder):
    sql = ROW_CAST_COLLISION_SETUP + """
    INSERT INTO dest (x, y) SELECT (s.r).x, u.r FROM (SELECT ROW(t1.a, t1.b)::t AS r FROM t1) s, (SELECT 5 AS r) u;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.holders[-1].transformed.statement.sql(dialect=DIALECT) == (
        "INSERT INTO public.dest (x, y) SELECT t1.a AS x, u.r AS y FROM public.t1 AS t1, (SELECT 5 AS r) AS u"
    )
    assert h.paths == [
        ["column[public.t1.a]", "column[public.dest.x]"],
        ["literal[5]", "column[u.r]", "column[public.dest.y]"],
    ]


def test__row_cast_same_derived_table_alias_in_different_scopes(holder):
    sql = ROW_CAST_COLLISION_SETUP + """
    INSERT INTO dest (x, y)
    SELECT (s.r).x, (SELECT (s.r).x FROM (SELECT ROW(t2.a + 1, t2.b)::t AS r FROM t2) s LIMIT 1)
    FROM (SELECT ROW(t1.a, t1.b)::t AS r FROM t1) s;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.holders[-1].transformed.statement.sql(dialect=DIALECT) == (
        "INSERT INTO public.dest (x, y) SELECT t1.a AS x, "
        "(SELECT t2.a + 1 AS x FROM public.t2 AS t2 LIMIT 1) AS y FROM public.t1 AS t1"
    )
    assert h.paths == [
        ["column[public.t1.a]", "column[public.dest.x]"],
        ["column[public.t2.a]", "function[ADD]", "column[public.dest.y]"],
        ["literal[1]", "function[ADD]", "column[public.dest.y]"],
    ]


def test__row_cast_field_access_through_a_star_passthrough(holder):
    sql = ROW_CAST_COLLISION_SETUP + """
    INSERT INTO dest (x, y)
    WITH c AS (SELECT ROW(t1.a, t1.b)::t AS r FROM t1)
    SELECT (d.r).x, (d.r).x FROM (SELECT * FROM c) d;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.holders[-1].transformed.statement.sql(dialect=DIALECT) == (
        "INSERT INTO public.dest (x, y) WITH c AS (SELECT t1.a AS x FROM public.t1 AS t1) "
        "SELECT c.x AS x, c.x AS y FROM c AS c"
    )
    assert h.paths == [
        ["column[public.t1.a]", "column[c.x]", "column[public.dest.x]"],
        ["column[public.t1.a]", "column[c.x]", "column[public.dest.y]"],
    ]
