import os
import sys

import pytest

from tests.new_fixtures import holder as holder

sys.path.append(os.path.join(os.path.dirname(__file__), "..", "..", ".."))


DIALECT = "postgres"


def test__select_into_table(holder):
    sql = """
    CREATE TABLE fruit.copied (name VARCHAR, kind VARCHAR);
    SELECT name, kind INTO fruit.copied FROM fruit.raw;
    """
    h = holder(sql=sql, dialect=DIALECT, with_tables=True)

    assert (
        h.queries_transformed[1].statement.sql(dialect=DIALECT)
        == "CREATE TABLE fruit.copied AS SELECT raw.name AS name, raw.kind AS kind FROM fruit.raw AS raw"
    )
    assert h.paths == [
        ["column[fruit.raw.name]", "column[fruit.copied.name]"],
        ["column[fruit.raw.kind]", "column[fruit.copied.kind]"],
    ]


def test__select_into_temp_table(holder):
    for into_clause in ["TEMP", "TEMPORARY TABLE"]:
        sql = f"""
        SELECT name, kind INTO {into_clause} tmp_fruit FROM fruit.raw;
        """
        h = holder(sql=sql, dialect=DIALECT, with_tables=True)

        assert (
            h.queries_transformed[0].statement.sql(dialect=DIALECT)
            == "CREATE TEMPORARY TABLE pg_temp.tmp_fruit AS SELECT raw.name AS name, raw.kind AS kind FROM fruit.raw AS raw"
        )
        assert h.paths == [
            ["column[fruit.raw.name]", "column[pg_temp.tmp_fruit.name]"],
            ["column[fruit.raw.kind]", "column[pg_temp.tmp_fruit.kind]"],
        ]


@pytest.mark.parametrize("columns", ["first_name, last_name", "*"])
def test__select_into_temp_table_unqualified_source(holder, columns):
    sql = f"""
    CREATE TABLE users (first_name text, last_name text);
    SELECT {columns} INTO TEMP TABLE temp_target FROM users;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert (
        h.queries_transformed[1].statement.sql(dialect=DIALECT)
        == "CREATE TEMPORARY TABLE pg_temp.temp_target AS SELECT users.first_name AS first_name, users.last_name AS last_name FROM public.users AS users"
    )
    assert h.paths == [
        ["column[public.users.first_name]", "column[pg_temp.temp_target.first_name]"],
        ["column[public.users.last_name]", "column[pg_temp.temp_target.last_name]"],
    ]
