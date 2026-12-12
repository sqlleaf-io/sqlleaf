import os
import sys

import pytest

from sqlleaf import exception
from tests.new_fixtures import holder as holder

sys.path.append(os.path.join(os.path.dirname(__file__), "..", "..", ".."))


DIALECT = "postgres"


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


# ---------------------------------------------------------------------------------------------------------------------
# Hidden columns
# ---------------------------------------------------------------------------------------------------------------------

HIDDEN_PREFIX = """
CREATE TABLE users(first_name text);
CREATE TABLE target(row_id tid);
"""


def test__fn_hidden_columns_match_call_notation(holder):
    sql_template = """
    CREATE TABLE users(first_name text);
    CREATE TABLE target(row_id tid, tx_id xid);

    INSERT INTO public.target (row_id, tx_id) SELECT {expr} FROM public.users u;
    """
    dot = holder(sql=sql_template.format(expr="u.ctid, u.xmin"), dialect=DIALECT)
    call = holder(sql=sql_template.format(expr="ctid(u), xmin(u)"), dialect=DIALECT)
    expected = (
        "INSERT INTO public.target (row_id, tx_id) SELECT u.ctid AS row_id, u.xmin AS tx_id FROM public.users AS u"
    )
    assert (
        dot.holders[2].transformed.statement.sql(dialect=DIALECT)
        == call.holders[2].transformed.statement.sql(dialect=DIALECT)
        == expected
    )
    assert dot.paths == call.paths
    assert dot.paths == [
        ["column[public.users.ctid]", "column[public.target.row_id]"],
        ["column[public.users.xmin]", "column[public.target.tx_id]"],
    ]
    assert dot.nodes_full == call.nodes_full


def test__fn_hidden_columns_other_system_columns_match_call_notation(holder):
    sql_template = """
    CREATE TABLE users(first_name text);
    CREATE TABLE target(table_oid oid, cmin_id cid, xmax_id xid);

    INSERT INTO public.target (table_oid, cmin_id, xmax_id) SELECT {expr} FROM public.users u;
    """
    dot = holder(sql=sql_template.format(expr="u.tableoid, u.cmin, u.xmax"), dialect=DIALECT)
    call = holder(sql=sql_template.format(expr="tableoid(u), cmin(u), xmax(u)"), dialect=DIALECT)
    expected = (
        "INSERT INTO public.target (table_oid, cmin_id, xmax_id) "
        "SELECT u.tableoid AS table_oid, u.cmin AS cmin_id, u.xmax AS xmax_id "
        "FROM public.users AS u"
    )
    assert (
        dot.holders[2].transformed.statement.sql(dialect=DIALECT)
        == call.holders[2].transformed.statement.sql(dialect=DIALECT)
        == expected
    )
    assert dot.paths == call.paths
    assert dot.paths == [
        ["column[public.users.tableoid]", "column[public.target.table_oid]"],
        ["column[public.users.cmin]", "column[public.target.cmin_id]"],
        ["column[public.users.xmax]", "column[public.target.xmax_id]"],
    ]
    assert dot.nodes_full == call.nodes_full


def test__fn_hidden_columns_excluded_from_select_star(holder):
    sql = """
    CREATE TABLE users(first_name text);
    CREATE TABLE copy AS SELECT * FROM public.users u;
    """
    h = holder(sql=sql, dialect=DIALECT)
    assert h.paths == [["column[public.users.first_name]", "column[public.copy.first_name]"]]


def test__fn_hidden_columns_unaliased_table_matches_call_notation(holder):
    stmt = "INSERT INTO public.target (row_id) SELECT {fn} FROM public.users;"
    _assert_equivalent(
        holder,
        HIDDEN_PREFIX + stmt.format(fn="ctid(users)"),
        HIDDEN_PREFIX + stmt.format(fn="users.ctid"),
    )


@pytest.mark.parametrize(
    "stmt",
    [
        pytest.param(
            "INSERT INTO public.target (row_id) SELECT u.first_name::text::tid FROM public.users u ORDER BY {fn}",
            id="order_by",
        ),
        pytest.param(
            "INSERT INTO public.target (row_id) SELECT u.ctid FROM public.users u WHERE {fn} = '(0,1)'::tid", id="where"
        ),
    ],
)
def test__fn_hidden_columns_in_other_clauses_match_call_notation(holder, stmt):
    _assert_equivalent(
        holder,
        HIDDEN_PREFIX + stmt.format(fn="ctid(u)") + ";",
        HIDDEN_PREFIX + stmt.format(fn="u.ctid") + ";",
    )


def test__fn_hidden_columns_in_join_condition_match_call_notation(holder):
    stmt = "INSERT INTO public.target (row_id) SELECT a.ctid FROM public.users a JOIN public.users b ON {cond};"
    _assert_equivalent(
        holder,
        HIDDEN_PREFIX + stmt.format(cond="ctid(a) = ctid(b)"),
        HIDDEN_PREFIX + stmt.format(cond="a.ctid = b.ctid"),
    )


def test__fn_hidden_columns_excluded_from_qualified_star(holder):
    sql = """
    CREATE TABLE users(first_name text);
    CREATE TABLE copy AS SELECT u.* FROM public.users u;
    """
    h = holder(sql=sql, dialect=DIALECT)
    assert h.paths == [["column[public.users.first_name]", "column[public.copy.first_name]"]]


@pytest.mark.parametrize(
    "source",
    [
        pytest.param("(SELECT * FROM public.users) s", id="subquery"),
        pytest.param("(WITH c AS (SELECT * FROM public.users) SELECT * FROM c) s", id="cte"),
    ],
)
def test__fn_hidden_columns_through_subquery_are_fails(holder, source):
    # Postgres: column s.ctid does not exist
    sql = HIDDEN_PREFIX + f"INSERT INTO public.target (row_id) SELECT s.ctid FROM {source};"
    with pytest.raises(exception.InvalidQueryError, match=r"Column s\.ctid does not exist"):
        holder(sql=sql, dialect=DIALECT)


def test__fn_hidden_columns_through_view_are_fails(holder):
    # Postgres: column v.ctid does not exist
    sql = (
        HIDDEN_PREFIX
        + """
    CREATE VIEW v AS SELECT * FROM public.users;
    INSERT INTO public.target (row_id) SELECT v.ctid FROM v;
    """
    )
    with pytest.raises(exception.InvalidQueryError, match=r"Column v\.ctid does not exist"):
        holder(sql=sql, dialect=DIALECT)


def test__fn_hidden_columns_exposed_through_view(holder):
    sql = (
        HIDDEN_PREFIX
        + """
    CREATE VIEW v AS SELECT u.ctid AS ctid, first_name FROM public.users u;
    INSERT INTO public.target (row_id) SELECT v.ctid FROM v;
    """
    )
    h = holder(sql=sql, dialect=DIALECT)
    assert h.paths == [
        ["column[public.users.ctid]", "column[public.v.ctid]", "column[public.target.row_id]"],
        ["column[public.users.first_name]", "column[public.v.first_name]"],
    ]


def test__fn_hidden_columns_materialized_view_has_system_columns(holder):
    # Postgres' materialized views have their own system columns
    sql = (
        HIDDEN_PREFIX
        + """
    CREATE MATERIALIZED VIEW v AS SELECT * FROM public.users;
    INSERT INTO public.target (row_id) SELECT v.ctid FROM v;
    """
    )
    h = holder(sql=sql, dialect=DIALECT)
    assert h.paths == [
        ["column[public.users.first_name]", "column[public.v.first_name]"],
        ["column[public.v.ctid]", "column[public.target.row_id]"],
    ]


def test__fn_hidden_columns_exposed_through_subquery_match_call_notation(holder):
    stmt = "INSERT INTO public.target (row_id) SELECT s.row_id FROM (SELECT {fn} AS row_id FROM public.users u) s;"
    _assert_equivalent(
        holder,
        HIDDEN_PREFIX + stmt.format(fn="ctid(u)"),
        HIDDEN_PREFIX + stmt.format(fn="u.ctid"),
    )
