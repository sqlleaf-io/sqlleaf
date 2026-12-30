import os
import sys

import pytest
import sqlglot

from sqlleaf.exception import InvalidQueryError, MappingError
from tests.new_fixtures import holder as holder

sys.path.append(os.path.join(os.path.dirname(__file__), "..", "..", ".."))

DIALECT = "postgres"


class TestDuplicates:
    def test__duplicate_table_fails(self, holder):
        sql = "CREATE TABLE t1 (a INT); CREATE TABLE t1 (a INT);"
        with pytest.raises(MappingError) as e:
            holder(sql=sql, dialect=DIALECT)
        assert e.value.args[0] == "Table 'public.t1' already exists."

    def test__duplicate_ctas_fails(self, holder):
        sql = "CREATE TABLE s (a INT); CREATE TABLE t1 AS SELECT a FROM s; CREATE TABLE t1 AS SELECT a FROM s;"
        with pytest.raises(MappingError) as e:
            holder(sql=sql, dialect=DIALECT)
        assert e.value.args[0] == "Table 'public.t1' already exists."

    def test__duplicate_table_then_ctas_fails(self, holder):
        sql = "CREATE TABLE s (a INT); CREATE TABLE t1 (a INT); CREATE TABLE t1 AS SELECT a FROM s;"
        with pytest.raises(MappingError) as e:
            holder(sql=sql, dialect=DIALECT)
        assert e.value.args[0] == "Table 'public.t1' already exists."

    def test__duplicate_view_fails(self, holder):
        sql = "CREATE TABLE s (a INT); CREATE VIEW v1 AS SELECT a FROM s; CREATE VIEW v1 AS SELECT a FROM s;"
        with pytest.raises(MappingError) as e:
            holder(sql=sql, dialect=DIALECT)
        assert e.value.args[0] == "View 'public.v1' already exists."

    def test__duplicate_table_then_view_fails(self, holder):
        sql = "CREATE TABLE s (a INT); CREATE VIEW s AS SELECT a FROM s;"
        with pytest.raises(MappingError) as e:
            holder(sql=sql, dialect=DIALECT)
        assert e.value.args[0] == "View 'public.s' already exists."

    def test__duplicate_materialized_view_fails(self, holder):
        sql = "CREATE TABLE s (a INT); CREATE MATERIALIZED VIEW mv1 AS SELECT a FROM s; CREATE MATERIALIZED VIEW mv1 AS SELECT a FROM s;"
        with pytest.raises(MappingError) as e:
            holder(sql=sql, dialect=DIALECT)
        assert e.value.args[0] == "View 'public.mv1' already exists."

    def test__duplicate_sequence_fails(self, holder):
        sql = "CREATE SEQUENCE seq1; CREATE SEQUENCE seq1;"
        with pytest.raises(MappingError) as e:
            holder(sql=sql, dialect=DIALECT)
        assert e.value.args[0] == "Sequence 'public.seq1' already exists."

    def test__duplicate_schema_fails(self, holder):
        sql = "CREATE SCHEMA sch1; CREATE SCHEMA sch1;"
        with pytest.raises(MappingError) as e:
            holder(sql=sql, dialect=DIALECT)
        assert e.value.args[0] == "Schema 'sch1' already exists."

    def test__duplicate_composite_type_fails(self, holder):
        sql = "CREATE TYPE ty1 AS (a INT); CREATE TYPE ty1 AS (a INT);"
        with pytest.raises(MappingError) as e:
            holder(sql=sql, dialect=DIALECT)
        assert e.value.args[0] == "Type 'public.ty1' already exists."

    def test__duplicate_enum_type_fails(self, holder):
        sql = "CREATE TYPE ty1 AS ENUM ('x'); CREATE TYPE ty1 AS ENUM ('x');"
        with pytest.raises(MappingError) as e:
            holder(sql=sql, dialect=DIALECT)
        assert e.value.args[0] == "Type 'public.ty1' already exists."

    def test__duplicate_function_fails(self, holder):
        sql = "CREATE FUNCTION f1(x INT) RETURNS INT AS $$ SELECT x $$ LANGUAGE SQL; CREATE FUNCTION f1(x INT) RETURNS INT AS $$ SELECT x $$ LANGUAGE SQL;"
        with pytest.raises(MappingError) as e:
            holder(sql=sql, dialect=DIALECT)
        assert e.value.args[0] == "Udf 'f1' already exists."

    def test__duplicate_procedure_fails(self, holder):
        sql = "CREATE PROCEDURE p1(x INT) LANGUAGE SQL AS $$ SELECT x $$; CREATE PROCEDURE p1(x INT) LANGUAGE SQL AS $$ SELECT x $$;"
        with pytest.raises(MappingError) as e:
            holder(sql=sql, dialect=DIALECT)
        assert e.value.args[0] == "Procedure 'p1' already exists."


TABLE_NOT_FOUND = "Could not find table 'missing'. Did you forget to define a 'CREATE TABLE' statement?"

MISSING_TABLE = {
    "insert_target": "CREATE TABLE s (a INT); INSERT INTO missing (a) SELECT a FROM s;",
    "update_target": "UPDATE missing SET a = 1;",
}


@pytest.mark.parametrize("sql", MISSING_TABLE.values(), ids=MISSING_TABLE.keys())
def test__missing_table_fails(holder, sql):
    with pytest.raises(MappingError) as e:
        holder(sql=sql, dialect=DIALECT)
    assert e.value.args[0] == TABLE_NOT_FOUND


MISSING_SOURCE = {
    "insert_source": "CREATE TABLE t (a INT); INSERT INTO t (a) SELECT a FROM missing;",
    "ctas_source": "CREATE TABLE t AS SELECT a FROM missing;",
    "view_source": "CREATE VIEW v AS SELECT a FROM missing;",
}


@pytest.mark.parametrize("sql", MISSING_SOURCE.values(), ids=MISSING_SOURCE.keys())
def test__missing_source_table_fails(holder, sql):
    with pytest.raises(sqlglot.errors.OptimizeError) as e:
        holder(sql=sql, dialect=DIALECT)
    assert e.value.args[0].startswith("Column 'a' could not be resolved.")


def test__missing_sequence_fails(holder):
    sql = "CREATE TABLE t (a INT); INSERT INTO t (a) SELECT nextval('missing_seq');"
    with pytest.raises(MappingError) as e:
        holder(sql=sql, dialect=DIALECT)
    assert (
        e.value.args[0]
        == "Could not find sequence 'missing_seq'. Did you forget to define a 'CREATE SEQUENCE' statement?"
    )


def test__missing_function_fails(holder):
    sql = "CREATE TABLE t (a INT); INSERT INTO t (a) SELECT missing_fn(1);"
    with pytest.raises(InvalidQueryError) as e:
        holder(sql=sql, dialect=DIALECT)
    assert e.value.args[0].startswith(
        "Function 'missing_fn' with 1 args is not in the function registry or object mapping"
    )


def test__call_missing_procedure_fails(holder):
    sql = """
    CREATE TABLE t (a INT);
    CALL missing_proc(1);
    """
    with pytest.raises(MappingError) as e:
        holder(sql=sql, dialect=DIALECT)
    assert (
        e.value.args[0]
        == "Could not find procedure 'missing_proc'. Did you forget to define a 'CREATE PROCEDURE' statement?"
    )


def test__row_cast_to_missing_type_fails(holder):
    sql = """
    CREATE TABLE t (a INT);
    INSERT INTO t (a) SELECT (ROW(1, 'x')::missing_type).a;
    """
    with pytest.raises(MappingError) as e:
        holder(sql=sql, dialect=DIALECT)
    assert e.value.args[0] == "Could not find type 'missing_type'. Did you forget to define a 'CREATE TYPE' statement?"


def test__create_table_with_missing_type_column_fails(holder):
    sql = """
    CREATE TABLE t (a INT, b missing_type);
    """
    with pytest.raises(MappingError) as e:
        holder(sql=sql, dialect=DIALECT)
    assert e.value.args[0] == "Could not find type 'missing_type'. Did you forget to define a 'CREATE TYPE' statement?"
