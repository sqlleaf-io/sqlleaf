import os
import sys

import pytest
import sqlglot

from tests.new_fixtures import holder as holder

sys.path.append(os.path.join(os.path.dirname(__file__), "..", "..", ".."))

DIALECT = "tsql"


def test__delete_output_into_fails(holder):
    with pytest.raises(sqlglot.errors.ParseError) as e:
        sql = """
        CREATE TABLE t1 (id INT, val INT);
        CREATE TABLE t2 (id INT, val INT);
        DELETE FROM t1 OUTPUT deleted.id, deleted.val INTO t2 (id, val) WHERE id = 1;
        """
        h = holder(sql=sql, dialect=DIALECT)
        assert h.paths == []
    assert e.value.args[0].startswith("Invalid expression / Unexpected token.")


def test__delete_top(holder):
    sql = """
    CREATE TABLE t1 (id INT, val INT);
    DELETE TOP (1) FROM t1 WHERE id > 0;
    """
    h = holder(sql=sql, dialect=DIALECT)
    assert h.holders[1].transformed.statement.sql(dialect=DIALECT) == "DELETE TOP(1) FROM master.dbo.t1"

    assert h.paths == []


def test__delete_alias_join(holder):
    sql = """
    CREATE TABLE t1 (id INT, val INT);
    CREATE TABLE t2 (id INT, val INT);
    DELETE a FROM t1 AS a INNER JOIN t2 AS b ON a.id = b.id WHERE b.val = 5;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.paths == []


def test__delete_from_join_fails(holder):
    with pytest.raises(sqlglot.errors.ParseError) as e:
        sql = """
        CREATE TABLE t1 (id INT, val INT);
        CREATE TABLE t2 (id INT, val INT);
        DELETE FROM t1 FROM t1 INNER JOIN t2 ON t1.id = t2.id WHERE t2.val = 5;
        """
        h = holder(sql=sql, dialect=DIALECT)
        assert h.paths == []
    assert e.value.args[0].startswith("Invalid expression / Unexpected token.")


def test__delete_output_into_without_where(holder):
    sql = """
    CREATE TABLE t1 (id INT, val INT);
    CREATE TABLE t2 (id INT, val INT);
    DELETE FROM t1 OUTPUT deleted.* INTO t2 (id, val);
    """
    h = holder(sql=sql, dialect=DIALECT)
    assert h.holders[2].transformed.statement.sql(dialect=DIALECT) == (
        "DELETE OUTPUT deleted.id, deleted.val INTO T2(id, val) FROM master.dbo.t1"
    )
    assert h.paths == [
        ["column[master.dbo.t1.id]", "column[master.dbo.t2.id]"],
        ["column[master.dbo.t1.val]", "column[master.dbo.t2.val]"],
    ]


def test__delete_where_exists(holder):
    sql = """
    CREATE TABLE t1 (id INT, val INT);
    CREATE TABLE t2 (id INT, val INT);
    DELETE FROM t1 WHERE EXISTS (SELECT 1 FROM t2 WHERE t2.id = t1.id);
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.paths == []


def test__delete_option_clause_fails(holder):
    with pytest.raises(sqlglot.errors.ParseError) as e:
        sql = """
        CREATE TABLE t1 (id INT, val INT);
        CREATE TABLE t2 (id INT, val INT);
        DELETE FROM t1 WHERE id IN (SELECT id FROM t2) OPTION (MAXDOP 1);
        """
        h = holder(sql=sql, dialect=DIALECT)
        assert h.paths == []
    assert e.value.args[0].startswith("Invalid expression / Unexpected token.")


def test__delete_cte_by_name(holder):
    sql = """
    CREATE TABLE t1 (id INT, val INT);
    WITH c AS (SELECT id, val FROM t1 WHERE id > 0) DELETE FROM c WHERE id = 2;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.paths == []


def test__delete_output_nested_in_insert(holder):
    with pytest.raises(sqlglot.errors.ParseError) as e:
        sql = """
        CREATE TABLE t1 (id INT, val INT);
        CREATE TABLE t2 (id INT, val INT);
        INSERT INTO t2 (id) SELECT d.id FROM (DELETE FROM t1 OUTPUT deleted.id) AS d;
        """
        h = holder(sql=sql, dialect=DIALECT)
        assert h.paths == [["column[master.dbo.t1.id]", "column[d.id]", "column[master.dbo.t2.id]"]]
        assert len(h.edges) == 2
    assert e.value.args[0].startswith("Expecting )")
