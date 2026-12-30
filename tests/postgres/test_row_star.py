import os
import sys

from tests.new_fixtures import holder as holder

sys.path.append(os.path.join(os.path.dirname(__file__), "..", "..", ".."))

DIALECT = "postgres"

COMMON_SQL = """
CREATE TYPE my_type AS (a INT, b TEXT, c FLOAT);
CREATE TABLE t1 (a INT, b TEXT, c FLOAT);
CREATE TABLE dest AS SELECT * FROM t1 WITH NO DATA;
"""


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
