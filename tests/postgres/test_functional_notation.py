import os
import sys

import pytest
import sqlglot

from sqlleaf import exception
from tests.new_fixtures import holder as holder

sys.path.append(os.path.join(os.path.dirname(__file__), "..", "..", ".."))


DIALECT = "postgres"


def test__fn_select(holder):
    sql = """
    CREATE TABLE source(name VARCHAR);
    CREATE TABLE target(name VARCHAR);

    INSERT INTO public.target (name) SELECT name(source) FROM public.source;
    """
    h = holder(sql=sql, dialect=DIALECT)
    assert (
        h.holders[2].transformed.statement.sql(dialect=DIALECT)
        == "INSERT INTO public.target (name) SELECT source.name AS name FROM public.source AS source"
    )
    assert h.paths == [["column[public.source.name]", "column[public.target.name]"]]
    assert h.nodes_full == [
        "column[name=name type=VARCHAR properties=[kind=table table=source schema=public]]",
        "column[name=name type=VARCHAR properties=[kind=table table=target schema=public]]",
    ]


def test__fn_select_alias(holder):
    sql = """
    CREATE TABLE source(name VARCHAR);
    CREATE TABLE target(name VARCHAR);

    INSERT INTO public.target (name) SELECT name(s) FROM public.source s;
    """
    h = holder(sql=sql, dialect=DIALECT)
    assert (
        h.holders[2].transformed.statement.sql(dialect=DIALECT)
        == "INSERT INTO public.target (name) SELECT s.name AS name FROM public.source AS s"
    )
    assert h.paths == [["column[public.source.name]", "column[public.target.name]"]]
    assert h.nodes_full == [
        "column[name=name type=VARCHAR properties=[kind=table table=source schema=public]]",
        "column[name=name type=VARCHAR properties=[kind=table table=target schema=public]]",
    ]


def test__fn_dot_notation_alias(holder):
    sql = """
    CREATE TABLE users(first_name text, last_name text);

    CREATE FUNCTION full_name(users) RETURNS text AS $$
        SELECT $1.first_name || ' ' || $1.last_name;
    $$ LANGUAGE SQL;

    CREATE TABLE target(full_name text);

    INSERT INTO public.target (full_name) SELECT u.full_name FROM public.users u;
    """
    h = holder(sql=sql, dialect=DIALECT)
    assert (
        h.holders[3].transformed.statement.sql(dialect=DIALECT)
        == "INSERT INTO public.target (full_name) SELECT (SELECT u.first_name || ' ' || u.last_name AS _col_0) AS full_name FROM public.users AS u"
    )
    assert h.paths == [
        ["column[public.users.first_name]", "function[DPIPE]", "function[DPIPE]", "column[public.target.full_name]"],
        ['literal[" "]', "function[DPIPE]", "function[DPIPE]", "column[public.target.full_name]"],
        ["column[public.users.last_name]", "function[DPIPE]", "column[public.target.full_name]"],
    ]


def test__fn_dot_notation_matches_call_notation(holder):
    sql_template = """
    CREATE TABLE users(first_name text, last_name text);

    CREATE FUNCTION full_name(users) RETURNS text AS $$
        SELECT $1.first_name || ' ' || $1.last_name;
    $$ LANGUAGE SQL;

    CREATE TABLE target(full_name text);

    INSERT INTO public.target (full_name) SELECT {expr} FROM public.users u;
    """
    dot = holder(sql=sql_template.format(expr="u.full_name"), dialect=DIALECT)
    call = holder(sql=sql_template.format(expr="full_name(u)"), dialect=DIALECT)
    expected = "INSERT INTO public.target (full_name) SELECT (SELECT u.first_name || ' ' || u.last_name AS _col_0) AS full_name FROM public.users AS u"
    assert (
        dot.holders[3].transformed.statement.sql(dialect=DIALECT)
        == call.holders[3].transformed.statement.sql(dialect=DIALECT)
        == expected
    )
    assert dot.paths == call.paths
    assert dot.nodes_full == call.nodes_full


def test__fn_call_row_matches_call_row_star(holder):
    sql_template = """
    CREATE TABLE users(first_name text, last_name text);

    CREATE FUNCTION full_name(users) RETURNS text AS $$
        SELECT $1.first_name || ' ' || $1.last_name;
    $$ LANGUAGE SQL;

    CREATE TABLE target(full_name text);

    INSERT INTO public.target (full_name) SELECT {expr} FROM public.users u;
    """
    row = holder(sql=sql_template.format(expr="full_name(u)"), dialect=DIALECT)
    row_star = holder(sql=sql_template.format(expr="full_name(u.*)"), dialect=DIALECT)
    expected = "INSERT INTO public.target (full_name) SELECT (SELECT u.first_name || ' ' || u.last_name AS _col_0) AS full_name FROM public.users AS u"
    assert (
        row.holders[3].transformed.statement.sql(dialect=DIALECT)
        == row_star.holders[3].transformed.statement.sql(dialect=DIALECT)
        == expected
    )
    assert row.paths == row_star.paths
    assert row.nodes_full == row_star.nodes_full


def test__fn_dot_notation_real_column_has_precedence(holder):
    sql = """
    CREATE TABLE users(first_name text, last_name text, full_name text);

    CREATE FUNCTION full_name(users) RETURNS text AS $$
        SELECT 'FUNC'::text;
    $$ LANGUAGE SQL;

    CREATE TABLE target(full_name text);

    INSERT INTO public.target (full_name) SELECT u.full_name FROM public.users u;
    """
    h = holder(sql=sql, dialect=DIALECT)
    assert (
        h.holders[3].transformed.statement.sql(dialect=DIALECT)
        == "INSERT INTO public.target (full_name) SELECT u.full_name AS full_name FROM public.users AS u"
    )
    assert h.paths == [["column[public.users.full_name]", "column[public.target.full_name]"]]
    assert h.nodes_full == [
        "column[name=full_name type=TEXT properties=[kind=table table=target schema=public]]",
        "column[name=full_name type=TEXT properties=[kind=table table=users schema=public]]",
    ]


# TODO: change the below test to confirm:
"""
In PostgreSQL, functional notation (func(table_row)) and attribute/dot notation (table_row.func) are interchangeable only
when a function takes a single argument of a composite type (such as a table row).
"""


def test__fn_call_with_additional_arguments(holder):
    sql = """
    CREATE TABLE users(first_name text, last_name text);

    CREATE FUNCTION calculate_bonus(users, int) RETURNS int AS $$
        SELECT $2 * 2;
    $$ LANGUAGE SQL;

    CREATE TABLE target(bonus int);

    INSERT INTO public.target (bonus) SELECT calculate_bonus(u, 2026) FROM public.users u;
    """
    h = holder(sql=sql, dialect=DIALECT)
    assert (
        h.holders[3].transformed.statement.sql(dialect=DIALECT)
        == "INSERT INTO public.target (bonus) SELECT (SELECT 4052 AS _col_0) AS bonus FROM public.users AS u"
    )
    assert h.paths == [["literal[4052]", "column[public.target.bonus]"]]


def test__fn_scalar_dot_notation_matches_call_notation(holder):
    sql_template = """
    CREATE TABLE users(email text);
    CREATE TABLE target(email text);

    INSERT INTO public.target (email) SELECT {expr} FROM public.users u;
    """
    call = holder(sql=sql_template.format(expr="lower(u.email)"), dialect=DIALECT)
    dot = holder(sql=sql_template.format(expr="(u.email).lower"), dialect=DIALECT)
    dot_2 = holder(sql=sql_template.format(expr="(u).email.lower"), dialect=DIALECT)
    expected = "INSERT INTO public.target (email) SELECT LOWER(u.email) AS email FROM public.users AS u"
    assert (
        dot.holders[2].transformed.statement.sql(dialect=DIALECT)
        == dot_2.holders[2].transformed.statement.sql(dialect=DIALECT)
        == call.holders[2].transformed.statement.sql(dialect=DIALECT)
        == expected
    )
    assert dot.paths == dot_2.paths == call.paths
    assert dot.nodes_full == dot_2.nodes_full == call.nodes_full


def test__fn_scalar_dot_notation_chained_matches_call_notation(holder):
    # Postgres rejects ((u.email).trim).lower since TRIM is a keyword, not a function; ltrim works.
    sql_template = """
    CREATE TABLE users(email text);
    CREATE TABLE target(email text);

    INSERT INTO public.target (email) SELECT {expr} FROM public.users u;
    """
    call = holder(sql=sql_template.format(expr="lower(ltrim(u.email))"), dialect=DIALECT)
    dot = holder(sql=sql_template.format(expr="((u.email).ltrim).lower"), dialect=DIALECT)
    expected = "INSERT INTO public.target (email) SELECT LOWER(LTRIM(u.email)) AS email FROM public.users AS u"
    assert (
        dot.holders[2].transformed.statement.sql(dialect=DIALECT)
        == call.holders[2].transformed.statement.sql(dialect=DIALECT)
        == expected
    )
    assert call.paths != []
    assert dot.paths == call.paths
    assert dot.nodes_full == call.nodes_full


SQL_WITH_UDF = """
CREATE TABLE users(first_name text, last_name text);

CREATE FUNCTION full_name(users) RETURNS text AS $$
    SELECT $1.first_name || ' ' || $1.last_name AS name;
$$ LANGUAGE SQL;

CREATE TABLE target(full_name text);

INSERT INTO public.target (full_name) SELECT {expr} FROM {source};
"""


@pytest.mark.parametrize(
    "expr",
    [
        "(u).full_name",
        "(u.*).full_name",
        "public.full_name(u)",
        "U.FULL_NAME",
        'u."full_name"',
    ],
)
def test__fn_composite_row_variants_match_call_notation(holder, expr):
    call = holder(sql=SQL_WITH_UDF.format(expr="full_name(u)", source="public.users u"), dialect=DIALECT)
    variant = holder(sql=SQL_WITH_UDF.format(expr=expr, source="public.users u"), dialect=DIALECT)
    assert (
        variant.holders[3].transformed.statement.sql(dialect=DIALECT)
        == call.holders[3].transformed.statement.sql(dialect=DIALECT)
        == "INSERT INTO public.target (full_name) "
        "SELECT (SELECT u.first_name || ' ' || u.last_name AS name) AS full_name "
        "FROM public.users AS u"
    )
    assert variant.paths == call.paths
    assert variant.nodes_full == call.nodes_full


@pytest.mark.parametrize(
    "expr",
    [
        "users.full_name",
        "public.users.full_name",
    ],
)
def test__fn_composite_row_unaliased_table_matches_call_notation(holder, expr):
    call = holder(sql=SQL_WITH_UDF.format(expr="full_name(users)", source="public.users"), dialect=DIALECT)
    variant = holder(sql=SQL_WITH_UDF.format(expr=expr, source="public.users"), dialect=DIALECT)
    expected = (
        "INSERT INTO public.target (full_name) "
        "SELECT (SELECT users.first_name || ' ' || users.last_name AS name) AS full_name "
        "FROM public.users AS users"
    )
    assert (
        variant.holders[3].transformed.statement.sql(dialect=DIALECT)
        == call.holders[3].transformed.statement.sql(dialect=DIALECT)
        == expected
    )
    assert variant.paths == call.paths
    assert variant.nodes_full == call.nodes_full


def test__fn_composite_row_subquery_alias_matches_call_notation(holder):
    call = holder(
        sql=SQL_WITH_UDF.format(expr="full_name(s)", source="(SELECT * FROM public.users) s"), dialect=DIALECT
    )
    dot = holder(sql=SQL_WITH_UDF.format(expr="s.full_name", source="(SELECT * FROM public.users) s"), dialect=DIALECT)
    assert dot.holders[3].transformed.statement.sql(dialect=DIALECT) == call.holders[3].transformed.statement.sql(
        dialect=DIALECT
    )
    assert call.paths != []
    assert dot.paths == call.paths
    assert dot.nodes_full == call.nodes_full


@pytest.mark.parametrize("expr", ["u.*", "(u).*", "(u.*).*"])
def test__fn_composite_row_star_matches_column_star(holder, expr):
    sql_template = """
    CREATE TABLE users(first_name text, last_name text);
    CREATE TABLE target(first_name text, last_name text);

    INSERT INTO public.target (first_name, last_name) SELECT {expr} FROM public.users u;
    """
    variant = holder(sql=sql_template.format(expr=expr), dialect=DIALECT)
    expected = (
        "INSERT INTO public.target (first_name, last_name) "
        "SELECT u.first_name AS first_name, u.last_name AS last_name "
        "FROM public.users AS u"
    )
    assert variant.holders[2].transformed.statement.sql(dialect=DIALECT) == expected


def test__fn_scalar_dot_notation_cast_base_matches_call_notation(holder):
    sql_template = """
    CREATE TABLE users(email text);
    CREATE TABLE target(email text);

    INSERT INTO public.target (email) SELECT {expr} FROM public.users u;
    """
    call = holder(sql=sql_template.format(expr="lower(u.email::text)"), dialect=DIALECT)
    dot = holder(sql=sql_template.format(expr="(u.email::text).lower"), dialect=DIALECT)
    assert dot.holders[2].transformed.statement.sql(dialect=DIALECT) == call.holders[2].transformed.statement.sql(
        dialect=DIALECT
    )
    assert call.paths != []
    assert dot.paths == call.paths
    assert dot.nodes_full == call.nodes_full


def test__fn_scalar_dot_notation_literal_base_matches_call_notation(holder):
    sql_template = """
    CREATE TABLE target(email text);

    INSERT INTO public.target (email) SELECT {expr};
    """
    call = holder(sql=sql_template.format(expr="upper('abc'::text)"), dialect=DIALECT)
    dot = holder(sql=sql_template.format(expr="('abc'::text).upper"), dialect=DIALECT)
    assert dot.holders[1].transformed.statement.sql(dialect=DIALECT) == call.holders[1].transformed.statement.sql(
        dialect=DIALECT
    )
    assert call.paths != []
    assert dot.paths == call.paths
    assert dot.nodes_full == call.nodes_full


def test__fn_scalar_dot_notation_unparenthesised_chain_matches_call_notation(holder):
    sql_template = """
    CREATE TABLE users(email text);
    CREATE TABLE target(email text);

    INSERT INTO public.target (email) SELECT {expr} FROM public.users u;
    """
    call = holder(sql=sql_template.format(expr="upper(lower(u.email))"), dialect=DIALECT)
    dot = holder(sql=sql_template.format(expr="(u.email).lower.upper"), dialect=DIALECT)
    assert dot.holders[2].transformed.statement.sql(dialect=DIALECT) == call.holders[2].transformed.statement.sql(
        dialect=DIALECT
    )
    assert call.paths != []
    assert dot.paths == call.paths
    assert dot.nodes_full == call.nodes_full


@pytest.mark.skip(reason="should raise error")
def test__fn_scalar_dot_notation_without_parentheses_is_fails(holder):
    # Needs to throw Postgres error: missing FROM-clause entry for table "email"
    sql = """
    CREATE TABLE users(email text);
    CREATE TABLE target(email text);

    INSERT INTO public.target (email) SELECT u.email.lower FROM public.users u;
    """
    with pytest.raises(Exception):
        holder(sql=sql, dialect=DIALECT)


# ---------------------------------------------------------------------------------------------------------------------
# Composite-row functions (full_name): other clauses
# ---------------------------------------------------------------------------------------------------------------------

ROW_PREFIX = """
CREATE TABLE users(first_name text, last_name text);

CREATE FUNCTION full_name(users) RETURNS text AS $$
    SELECT $1.first_name || ' ' || $1.last_name;
$$ LANGUAGE SQL;

CREATE TABLE target(full_name text);
"""


@pytest.mark.parametrize(
    "stmt",
    [
        pytest.param(
            "SELECT u.first_name FROM public.users u JOIN public.users b ON {fn} = b.first_name", id="join_on"
        ),
        pytest.param("SELECT l.x FROM public.users u, LATERAL (SELECT {fn} AS x) l", id="lateral"),
        pytest.param("WITH c AS (SELECT {fn} AS x FROM public.users u) SELECT x FROM c", id="cte"),
        pytest.param("SELECT u.first_name FROM public.users u WHERE {fn} = 'a b'", id="where"),
        pytest.param("SELECT u.first_name FROM public.users u ORDER BY {fn}", id="order_by"),
        pytest.param("SELECT u.first_name FROM public.users u GROUP BY u.first_name, {fn}", id="group_by"),
        pytest.param("SELECT row_number() OVER (PARTITION BY {fn}) FROM public.users u", id="window_partition_by"),
        pytest.param("SELECT DISTINCT {fn} FROM public.users u", id="distinct"),
        pytest.param("SELECT {fn} FROM public.users u UNION SELECT first_name FROM public.users", id="union"),
        pytest.param("SELECT {fn} FROM public.users u INTERSECT SELECT first_name FROM public.users", id="intersect"),
    ],
)
def test__fn_composite_row_in_other_clauses_matches_call_notation(holder, stmt):
    statement = "INSERT INTO public.target (full_name) " + stmt
    _assert_equivalent(
        holder,
        ROW_PREFIX + statement.format(fn="full_name(u)") + ";",
        ROW_PREFIX + statement.format(fn="u.full_name") + ";",
    )


# ---------------------------------------------------------------------------------------------------------------------
# Composite-row functions (full_name): other statements
# ---------------------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "stmt",
    [
        pytest.param(
            "UPDATE public.target t SET full_name = {fn} FROM public.users u WHERE t.full_name = u.first_name",
            id="update",
        ),
        pytest.param(
            "MERGE INTO public.target t USING public.users u ON t.full_name = u.first_name "
            "WHEN MATCHED THEN UPDATE SET full_name = {fn} WHEN NOT MATCHED THEN INSERT (full_name) VALUES ({fn})",
            id="merge",
        ),
        pytest.param("CREATE TABLE copy AS SELECT {fn} AS full_name FROM public.users u", id="create_table_as"),
        pytest.param("CREATE VIEW v AS SELECT {fn} AS full_name FROM public.users u", id="create_view"),
    ],
)
def test__fn_composite_row_in_other_statements_matches_call_notation(holder, stmt):
    _assert_equivalent(
        holder,
        ROW_PREFIX + stmt.format(fn="full_name(u)") + ";",
        ROW_PREFIX + stmt.format(fn="u.full_name") + ";",
    )


def test__fn_composite_row_insert_returning_matches_call_notation(holder):
    stmt = "INSERT INTO public.users (first_name, last_name) VALUES ('a', 'b') RETURNING {fn}"
    _assert_equivalent(
        holder,
        ROW_PREFIX + stmt.format(fn="full_name(users)") + ";",
        ROW_PREFIX + stmt.format(fn="users.full_name") + ";",
        require_paths=False,
    )


# ---------------------------------------------------------------------------------------------------------------------
# Composite-row functions (full_name): CTE alias and views
# ---------------------------------------------------------------------------------------------------------------------


def test__fn_composite_row_cte_alias_matches_call_notation(holder):
    stmt = "INSERT INTO public.target (full_name) WITH c AS (SELECT * FROM public.users) SELECT {fn} FROM c"
    _assert_equivalent(
        holder,
        ROW_PREFIX + stmt.format(fn="full_name(c)") + ";",
        ROW_PREFIX + stmt.format(fn="c.full_name") + ";",
    )


def test__fn_composite_row_view_alias_is_fails(holder):
    # Postgres: column v.full_name does not exist (the view's row type is not the table's row type)
    sql = (
        ROW_PREFIX
        + """
    CREATE VIEW v AS SELECT * FROM public.users;
    INSERT INTO public.target (full_name) SELECT v.full_name FROM v;
    """
    )
    with pytest.raises(
        exception.InvalidQueryError,
        match=r"Identifier 'v.full_name' is neither a column nor a UDF that takes a row-type parameter.",
    ):
        holder(sql=sql, dialect=DIALECT)


# ---------------------------------------------------------------------------------------------------------------------
# Composite-row functions (full_name): joins, overloads, collisions, mixed and nested use
# ---------------------------------------------------------------------------------------------------------------------


def test__fn_composite_row_self_join_aliases_stay_separate(holder):
    sql = (
        ROW_PREFIX
        + """
    CREATE TABLE target2(a text, b text);
    INSERT INTO public.target2 (a, b) SELECT {a}, {b} FROM public.users a JOIN public.users b ON a.first_name = b.first_name;
    """
    )
    _assert_equivalent(
        holder,
        sql.format(a="full_name(a)", b="full_name(b)"),
        sql.format(a="a.full_name", b="b.full_name"),
    )


def test__fn_composite_row_overloads_on_different_tables_match_call_notation(holder):
    sql = (
        ROW_PREFIX
        + """
    CREATE TABLE contractors(company text);
    CREATE FUNCTION full_name(contractors) RETURNS text AS $$
        SELECT upper($1.company);
    $$ LANGUAGE SQL;

    CREATE TABLE target2(a text, b text);
    INSERT INTO public.target2 (a, b) SELECT {a}, {b} FROM public.users u, public.contractors c;
    """
    )
    _assert_equivalent(
        holder,
        sql.format(a="full_name(u)", b="full_name(c)"),
        sql.format(a="u.full_name", b="c.full_name"),
    )


def test__fn_composite_row_name_collision_with_real_column_in_other_table(holder):
    sql = (
        ROW_PREFIX
        + """
    CREATE TABLE people(full_name text);
    CREATE TABLE target2(a text, b text);
    INSERT INTO public.target2 (a, b) SELECT {a}, p.full_name FROM public.users u, public.people p;
    """
    )
    _assert_equivalent(
        holder,
        sql.format(a="full_name(u)"),
        sql.format(a="u.full_name"),
    )


def test__fn_composite_row_same_alias_in_nested_scope_is_resolved_per_scope(holder):
    # The inner `u` is a different table, which has a real column named full_name. The outer `u.full_name` is still a function.
    sql = (
        ROW_PREFIX
        + """
    CREATE TABLE contractors(full_name text);
    INSERT INTO public.target (full_name)
    SELECT {fn} FROM public.users u WHERE EXISTS (SELECT 1 FROM public.contractors u WHERE u.full_name = 'x');
    """
    )
    _assert_equivalent(
        holder,
        sql.format(fn="full_name(u)"),
        sql.format(fn="u.full_name"),
    )


def test__fn_composite_row_subquery_star_does_not_include_tables_of_nested_subqueries(holder):
    # contractors.full_name is a real column, but it is not an output of the subquery s
    sql = (
        ROW_PREFIX
        + """
    CREATE TABLE contractors(full_name text);
    INSERT INTO public.target (full_name)
    SELECT {fn} FROM (SELECT * FROM public.users u JOIN (SELECT 1 AS one FROM public.contractors) y ON true) s;
    """
    )
    _assert_equivalent(
        holder,
        sql.format(fn="full_name(s)"),
        sql.format(fn="s.full_name"),
    )


@pytest.mark.parametrize(
    "template",
    [
        "upper({fn})",
        "{fn} || 'x'",
        "COALESCE({fn}, '')",
        "CASE WHEN u.first_name IS NULL THEN {fn} ELSE 'none' END",
    ],
)
def test__fn_composite_row_nested_use_matches_call_notation(holder, template):
    stmt = "INSERT INTO public.target (full_name) SELECT " + template + " FROM public.users u;"
    _assert_equivalent(
        holder,
        ROW_PREFIX + stmt.format(fn="full_name(u)"),
        ROW_PREFIX + stmt.format(fn="u.full_name"),
    )


# ---------------------------------------------------------------------------------------------------------------------
# Composite-row functions: extra arguments
# ---------------------------------------------------------------------------------------------------------------------

BONUS_PREFIX = """
CREATE TABLE users(first_name text, last_name text);

CREATE FUNCTION calculate_bonus(users, int) RETURNS int AS $$
    SELECT $2 * 2;
$$ LANGUAGE SQL;

CREATE TABLE target(bonus int);
"""


@pytest.mark.parametrize("expr", ["u.calculate_bonus", "(u).calculate_bonus"])
def test__fn_dot_notation_with_additional_arguments_is_fails(holder, expr):
    # Postgres: column u.calculate_bonus does not exist (dot notation only works for single-argument functions)
    sql = BONUS_PREFIX + f"INSERT INTO public.target (bonus) SELECT {expr} FROM public.users u;"
    with pytest.raises(
        exception.InvalidQueryError,
        match=r"Identifier 'u.calculate_bonus' is neither a column nor a UDF that takes a row-type parameter.",
    ):
        holder(sql=sql, dialect=DIALECT)


# ---------------------------------------------------------------------------------------------------------------------
# Functions on a composite column, functions returning a row, row constructors
# ---------------------------------------------------------------------------------------------------------------------

COMPOSITE_COLUMN_PREFIX = """
CREATE TYPE address AS (city text, zip text);
CREATE TABLE users(email text, address address);

CREATE FUNCTION city_upper(address) RETURNS text AS $$
    SELECT upper($1.city);
$$ LANGUAGE SQL;

CREATE TABLE target(email text);
"""


def test__fn_composite_column_function_matches_call_notation(holder):
    stmt = "INSERT INTO public.target (email) SELECT {fn} FROM public.users u;"
    _assert_equivalent(
        holder,
        COMPOSITE_COLUMN_PREFIX + stmt.format(fn="city_upper(u.address)"),
        COMPOSITE_COLUMN_PREFIX + stmt.format(fn="(u.address).city_upper"),
    )


def test__fn_composite_column_field_access_is_lineage(holder):
    sql = COMPOSITE_COLUMN_PREFIX + "INSERT INTO public.target (email) SELECT (u.address).city FROM public.users u;"
    h = holder(sql=sql, dialect=DIALECT)
    assert h.paths != []


def test__fn_composite_column_field_then_scalar_function_matches_call_notation(holder):
    stmt = "INSERT INTO public.target (email) SELECT {fn} FROM public.users u;"
    _assert_equivalent(
        holder,
        COMPOSITE_COLUMN_PREFIX + stmt.format(fn="lower((u.address).city)"),
        COMPOSITE_COLUMN_PREFIX + stmt.format(fn="((u.address).city).lower"),
    )


def test__fn_composite_row_result_as_scalar_then_scalar_function_matches_call_notation(holder):
    stmt = "INSERT INTO public.target (full_name) SELECT {fn} FROM public.users u;"
    _assert_equivalent(
        holder,
        ROW_PREFIX + stmt.format(fn="lower(full_name(u))"),
        ROW_PREFIX + stmt.format(fn="(u.full_name).lower"),
    )


MANAGER_PREFIX = """
CREATE TABLE employees(id int, name text, manager_id int);

CREATE FUNCTION get_manager(employees) RETURNS employees AS $$
    SELECT m.* FROM employees m WHERE m.id = $1.manager_id;
$$ LANGUAGE SQL;
"""


def test__fn_row_returning_function_field_matches_call_notation(holder):
    sql = (
        MANAGER_PREFIX
        + """
    CREATE TABLE target(name text);
    INSERT INTO public.target (name) SELECT {fn} FROM public.employees e;
    """
    )
    _assert_equivalent(
        holder,
        sql.format(fn="(get_manager(e)).name"),
        sql.format(fn="(e.get_manager).name"),
    )


def test__fn_row_returning_function_star_matches_call_notation(holder):
    sql = (
        MANAGER_PREFIX
        + """
    CREATE TABLE target(id int, name text, manager_id int);
    INSERT INTO public.target (id, name, manager_id) SELECT {fn} FROM public.employees e;
    """
    )
    _assert_equivalent(
        holder,
        sql.format(fn="(get_manager(e)).*"),
        sql.format(fn="(e.get_manager).*"),
    )


def test__fn_row_constructor_matches_call_notation(holder):
    stmt = "INSERT INTO public.target (full_name) SELECT {fn};"
    _assert_equivalent(
        holder,
        ROW_PREFIX + stmt.format(fn="full_name(ROW('Jane', 'Doe')::users)"),
        ROW_PREFIX + stmt.format(fn="(ROW('Jane', 'Doe')::users).full_name"),
    )


def test__fn_row_field_then_scalar_function(holder):
    sql = ROW_PREFIX + "INSERT INTO public.target (full_name) SELECT ((ROW('Jane', 'Doe')::users).first_name).lower;"
    h = holder(sql=sql, dialect=DIALECT)
    assert (
        h.holders[3].transformed.statement.sql(dialect=DIALECT)
        == "INSERT INTO public.target (full_name) SELECT LOWER('Jane') AS full_name"
    )
    assert h.paths != []


# ---------------------------------------------------------------------------------------------------------------------
# Composite-row functions: schema-qualified, quoting and case, table-qualified star
# ---------------------------------------------------------------------------------------------------------------------


def test__fn_composite_row_function_in_other_schema_is_resolved(holder):
    sql = """
    CREATE SCHEMA other;
    CREATE TABLE users(first_name text, last_name text);

    CREATE FUNCTION other.full_name(users) RETURNS text AS $$
        SELECT $1.first_name || ' ' || $1.last_name;
    $$ LANGUAGE SQL;

    CREATE TABLE target(full_name text);
    INSERT INTO public.target (full_name) SELECT other.full_name(u) FROM public.users u;
    """
    h = holder(sql=sql, dialect=DIALECT)
    assert h.paths != []
    assert all(
        path[0] in ("column[public.users.first_name]", "column[public.users.last_name]", 'literal[" "]')
        for path in h.paths
    )


def test__fn_composite_row_quoted_alias_matches_call_notation(holder):
    stmt = 'INSERT INTO public.target (full_name) SELECT {fn} FROM public.users "U";'
    _assert_equivalent(
        holder,
        ROW_PREFIX + stmt.format(fn='full_name("U")'),
        ROW_PREFIX + stmt.format(fn='"U".full_name'),
    )


def test__fn_composite_row_quoted_uppercase_function_name_is_fails(holder):
    # Postgres: column u.FULL_NAME does not exist (quoted names are case-sensitive)
    sql = ROW_PREFIX + 'INSERT INTO public.target (full_name) SELECT u."FULL_NAME" FROM public.users u;'
    with pytest.raises(sqlglot.errors.OptimizeError, match=r"Unknown column: FULL_NAME"):
        holder(sql=sql, dialect=DIALECT)


def test__fn_composite_row_table_qualified_star_matches_call_notation(holder):
    stmt = "INSERT INTO public.target (full_name) SELECT {fn} FROM public.users;"
    _assert_equivalent(
        holder,
        ROW_PREFIX + stmt.format(fn="full_name(users)"),
        ROW_PREFIX + stmt.format(fn="full_name(users.*)"),
    )


# ---------------------------------------------------------------------------------------------------------------------
# Scalar dot notation: base expressions and base types
# ---------------------------------------------------------------------------------------------------------------------

SCALAR_PREFIX = """
CREATE TABLE users(first_name text, last_name text, email text, n int, price numeric, created_at timestamp);
CREATE TABLE target(email text);
"""


@pytest.mark.parametrize("call, dot", [("sum(u.n)", "(u.n).sum"), ("max(u.n)", "(u.n).max")])
def test__fn_scalar_dot_notation_aggregates_match_call_notation(holder, call, dot):
    # Postgres accepts aggregate functions in attribute notation
    stmt = "INSERT INTO public.target (email) SELECT {fn} FROM public.users u;"
    _assert_equivalent(
        holder,
        SCALAR_PREFIX + stmt.format(fn=call),
        SCALAR_PREFIX + stmt.format(fn=dot),
    )


@pytest.mark.parametrize("dot", ["(u.email).LOWER", '(u.email)."lower"'])
def test__fn_scalar_dot_notation_case_and_quoting_match_call_notation(holder, dot):
    stmt = "INSERT INTO public.target (email) SELECT {fn} FROM public.users u;"
    _assert_equivalent(
        holder,
        SCALAR_PREFIX + stmt.format(fn="lower(u.email)"),
        SCALAR_PREFIX + stmt.format(fn=dot),
    )


@pytest.mark.parametrize(
    "stmt",
    [
        pytest.param(
            "INSERT INTO public.target (email) SELECT u.email FROM public.users u WHERE {fn} = 'x'", id="where"
        ),
        pytest.param(
            "INSERT INTO public.target (email) SELECT u.email FROM public.users u ORDER BY {fn}", id="order_by"
        ),
        pytest.param(
            "INSERT INTO public.target (email) SELECT u.email FROM public.users u GROUP BY u.email, {fn}", id="group_by"
        ),
        pytest.param(
            "INSERT INTO public.target (email) SELECT u.email FROM public.users u JOIN public.users b ON {fn} = b.email",
            id="join_on",
        ),
    ],
)
def test__fn_scalar_dot_notation_in_other_clauses_matches_call_notation(holder, stmt):
    _assert_equivalent(
        holder,
        SCALAR_PREFIX + stmt.format(fn="lower(u.email)") + ";",
        SCALAR_PREFIX + stmt.format(fn="(u.email).lower") + ";",
    )


@pytest.mark.parametrize(
    "stmt",
    [
        pytest.param("INSERT INTO public.target (email) SELECT DISTINCT {fn} FROM public.users u;", id="distinct"),
        pytest.param(
            "INSERT INTO public.target (email) SELECT {fn} FROM public.users u UNION SELECT email FROM public.users;",
            id="union",
        ),
        pytest.param(
            "INSERT INTO public.target (email) SELECT {fn} FROM public.users u INTERSECT SELECT email FROM public.users;",
            id="intersect",
        ),
        pytest.param(
            "INSERT INTO public.target (email) SELECT unnest(string_to_array({fn}, ',')) FROM public.users u;",
            id="unnest",
        ),
    ],
)
def test__fn_scalar_dot_notation_in_set_operations_matches_call_notation(holder, stmt):
    _assert_equivalent(
        holder,
        SCALAR_PREFIX + stmt.format(fn="lower(u.email)"),
        SCALAR_PREFIX + stmt.format(fn="(u.email).lower"),
    )


# ---------------------------------------------------------------------------------------------------------------------
# Other combinations: PL/pgSQL bodies and other dialects
# ---------------------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "expr, rewritten, function",
    [
        ("row_to_json(u.*)::text", "CAST(ROW_TO_JSON(ROW(u.first_name, u.last_name)) AS TEXT)", "ROW_TO_JSON"),
        ("row_to_json(u)::text", "CAST(ROW_TO_JSON(ROW(u.first_name, u.last_name)) AS TEXT)", "ROW_TO_JSON"),
        ("count(u.*)::text", "CAST(COUNT(ROW(u.first_name, u.last_name)) AS TEXT)", "COUNT"),
    ],
)
def test__fn_whole_row_passed_to_builtin_function(holder, expr, rewritten, function):
    sql = f"""
    CREATE TABLE users(first_name text, last_name text);
    CREATE TABLE target(first_name text, last_name text);

    INSERT INTO public.target (first_name, last_name) SELECT {expr} AS first_name, u.last_name FROM public.users u;
    """
    h = holder(sql=sql, dialect=DIALECT)
    assert (
        h.holders[2].transformed.statement.sql(dialect=DIALECT)
        == f"INSERT INTO public.target (first_name, last_name) SELECT {rewritten} AS first_name, u.last_name AS last_name FROM public.users AS u"
    )
    assert h.paths == [
        [
            "column[public.users.first_name]",
            "function[ROW]",
            f"function[{function}]",
            "function[CAST]",
            "column[public.target.first_name]",
        ],
        ["column[public.users.last_name]", "column[public.target.last_name]"],
        [
            "column[public.users.last_name]",
            "function[ROW]",
            f"function[{function}]",
            "function[CAST]",
            "column[public.target.first_name]",
        ],
    ]


def test__fn_whole_row_in_cast(holder):
    sql = """
    CREATE TABLE users(first_name text, last_name text);
    CREATE TABLE target(first_name text, last_name text);

    INSERT INTO public.target (first_name, last_name) SELECT (u.*)::text AS first_name, u.last_name FROM public.users u;
    """
    h = holder(sql=sql, dialect=DIALECT)
    assert (
        h.holders[2].transformed.statement.sql(dialect=DIALECT)
        == "INSERT INTO public.target (first_name, last_name) SELECT CAST(ROW(u.first_name, u.last_name) AS TEXT) AS first_name, u.last_name AS last_name FROM public.users AS u"
    )
    assert h.paths == [
        ["column[public.users.first_name]", "function[ROW]", "function[CAST]", "column[public.target.first_name]"],
        ["column[public.users.last_name]", "column[public.target.last_name]"],
        ["column[public.users.last_name]", "function[ROW]", "function[CAST]", "column[public.target.first_name]"],
    ]


def test__fn_whole_row_call_notation_matches_star(holder):
    sql_template = """
    CREATE TABLE users(first_name text, last_name text);
    CREATE TABLE target(first_name text, last_name text);

    INSERT INTO public.target (first_name, last_name) SELECT {expr}::text AS first_name, u.last_name FROM public.users u;
    """
    call = holder(sql=sql_template.format(expr="row_to_json(u)"), dialect=DIALECT)
    star = holder(sql=sql_template.format(expr="row_to_json(u.*)"), dialect=DIALECT)
    assert call.paths == star.paths
    assert call.nodes_full == star.nodes_full
    assert "public.users.row_to_json" not in "".join(call.nodes)


def test__fn_star_on_function_composite_return(holder):
    sql = """
    CREATE TABLE users(first_name text, last_name text);
    CREATE TABLE target(first_name text, last_name text);

    CREATE FUNCTION get_user() RETURNS users AS $$ SELECT m.* FROM users m LIMIT 1 $$ LANGUAGE SQL;

    INSERT INTO public.target (first_name, last_name) SELECT (get_user()).* FROM public.users u;
    """
    h = holder(sql=sql, dialect=DIALECT)
    assert (
        h.holders[3].transformed.statement.sql(dialect=DIALECT)
        == "INSERT INTO public.target (first_name, last_name) SELECT (SELECT m.first_name AS first_name, m.last_name AS last_name FROM public.users AS m LIMIT 1).first_name AS first_name, (SELECT m.first_name AS first_name, m.last_name AS last_name FROM public.users AS m LIMIT 1).last_name AS last_name FROM public.users AS u"
    )
    assert h.paths == [
        ["column[public.users.first_name]", "column[public.target.first_name]"],
        ["column[public.users.last_name]", "column[public.target.last_name]"],
    ]


def test__fn_whole_row_in_is_not_null(holder):
    sql = """
    CREATE TABLE users(first_name text, last_name text);
    CREATE TABLE target(first_name text, last_name text);

    INSERT INTO public.target (first_name, last_name) SELECT (u.*) IS NOT NULL AS first_name, u.last_name FROM public.users u;
    """
    h = holder(sql=sql, dialect=DIALECT)
    assert (
        h.holders[2].transformed.statement.sql(dialect=DIALECT)
        == "INSERT INTO public.target (first_name, last_name) SELECT ROW(u.first_name, u.last_name) IS NOT NULL AS first_name, u.last_name AS last_name FROM public.users AS u"
    )
    assert h.paths == [
        ["column[public.users.first_name]", "function[ROW]", "function[IS]", "column[public.target.first_name]"],
        ["column[public.users.last_name]", "column[public.target.last_name]"],
        ["column[public.users.last_name]", "function[ROW]", "function[IS]", "column[public.target.first_name]"],
        ["null[NULL]", "function[IS]", "column[public.target.first_name]"],
    ]


def test__fn_whole_row_in_comparison(holder):
    sql = """
    CREATE TABLE users(first_name text, last_name text);
    CREATE TABLE target(first_name text, last_name text);

    INSERT INTO public.target (first_name, last_name) SELECT (u.*) = (u.*) AS first_name, u.last_name FROM public.users u;
    """
    h = holder(sql=sql, dialect=DIALECT)
    assert "public.users.*" not in "".join(h.nodes)


def test__fn_whole_row_in_case_condition_is_not_lineage(holder):
    sql = """
    CREATE TABLE users(first_name text, last_name text);
    CREATE TABLE target(first_name text, last_name text);

    INSERT INTO public.target (first_name, last_name) SELECT CASE WHEN (u.*) = (u.*) THEN 'a' ELSE 'b' END AS first_name, u.last_name FROM public.users u;
    """
    h = holder(sql=sql, dialect=DIALECT)
    assert (
        h.holders[2].transformed.statement.sql(dialect=DIALECT) == "INSERT INTO public.target (first_name, last_name) "
        "SELECT CASE WHEN ROW(u.first_name, u.last_name) = ROW(u.first_name, u.last_name) THEN 'a' ELSE 'b' END AS first_name, u.last_name AS last_name "
        "FROM public.users AS u"
    )
    assert "public.users.*" not in "".join(h.nodes)
    assert h.paths == [
        ['literal["b"]', "column[public.target.first_name]"],
        ['literal["a"]', "column[public.target.first_name]"],
        ["column[public.users.last_name]", "column[public.target.last_name]"],
    ]


@pytest.mark.parametrize(
    "expr, plain",
    [
        ("row_to_json((u.*))::text", "row_to_json(u.*)::text"),
        ("row_to_json((u))::text", "row_to_json(u)::text"),
        ("row_to_json(((u.*)))::text", "row_to_json(u.*)::text"),
        ("coalesce((u.*), (u.*))::text", "coalesce(u.*, u.*)::text"),
        ("count((u.*))::text", "count(u.*)::text"),
        ("array[(u.*)]::text", "array[u.*]::text"),
        ("array[(u)]::text", "array[u]::text"),
    ],
)
def test__fn_parenthesised_whole_row_matches_plain(holder, expr, plain):
    sql = """
    CREATE TABLE users(first_name text, last_name text);
    CREATE TABLE target(first_name text);

    INSERT INTO public.target (first_name) SELECT {expr} AS first_name FROM public.users u;
    """
    wrapped = holder(sql=sql.format(expr=expr), dialect=DIALECT)
    unwrapped = holder(sql=sql.format(expr=plain), dialect=DIALECT)
    assert "public.users.*" not in "".join(wrapped.nodes)
    assert wrapped.paths == unwrapped.paths
    assert wrapped.nodes_full == unwrapped.nodes_full


@pytest.mark.parametrize(
    "expr, plain",
    [
        ("(u)::text", "u::text"),
        ("(u.*)::text", "u.*::text"),
        ("(u IS NOT NULL)::text", "(u.* IS NOT NULL)::text"),
        ("((u) IS NOT NULL)::text", "(u.* IS NOT NULL)::text"),
        ("(u = u)::text", "(u.* = u.*)::text"),
        ("(u || 'x')", "(u.* || 'x')"),
    ],
)
def test__fn_bare_table_alias_as_row_value_matches_star(holder, expr, plain):
    sql = """
    CREATE TABLE users(first_name text, last_name text);
    CREATE TABLE target(first_name text);

    INSERT INTO public.target (first_name) SELECT {expr} AS first_name FROM public.users u;
    """
    bare = holder(sql=sql.format(expr=expr), dialect=DIALECT)
    star = holder(sql=sql.format(expr=plain), dialect=DIALECT)
    assert {"column[public.users.first_name]", "column[public.users.last_name]"} <= set(bare.nodes)
    assert bare.paths == star.paths


def _assert_equivalent(
    holder, call_sql: str, variant_sql: str, require_paths: bool = True, dialect: str = DIALECT
) -> None:
    call = holder(sql=call_sql, dialect=dialect)
    variant = holder(sql=variant_sql, dialect=dialect)
    assert variant.holders[-1].transformed.statement.sql(dialect=dialect) == call.holders[-1].transformed.statement.sql(
        dialect=dialect
    )
    if require_paths:
        assert call.paths != []
    assert variant.paths == call.paths
    assert variant.nodes_full == call.nodes_full
