import os
import sys

import pytest
import sqlglot

from tests.new_fixtures import holder as holder

sys.path.append(os.path.join(os.path.dirname(__file__), "..", "..", ".."))

DIALECT = "tsql"


def test__insert_basic(holder):
    sql = """
    CREATE TABLE target (id INT, name VARCHAR(50));

    INSERT INTO target (id, name)
    VALUES (1, 'Alice');
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.paths == [
        ["literal[1]", "column[master.dbo.target.id]"],
        ['literal["Alice"]', "column[master.dbo.target.name]"],
    ]
    assert len(h.edges) == 2


# TODO: this should be a series
def test__insert_default_values(holder):
    sql = """
    CREATE TABLE target (id INT IDENTITY(1,1), created_at DATETIME DEFAULT GETDATE());

    INSERT INTO target DEFAULT VALUES;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.paths == [
        ["null[NULL]", "column[master.dbo.target.id]"],
        ["function[GETDATE]", "column[master.dbo.target.created_at]"],
    ]
    assert len(h.edges) == 2


def test__insert_select_top(holder):
    sql = """
    CREATE TABLE source (name VARCHAR(50));
    CREATE TABLE target (name VARCHAR(50));

    INSERT INTO target (name)
    SELECT TOP (10) name FROM source ORDER BY name;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.paths == [["column[master.dbo.source.name]", "column[master.dbo.target.name]"]]
    assert len(h.edges) == 1


def test__insert_with_table_hint(holder):
    with pytest.raises(sqlglot.errors.ParseError) as e:
        sql = """
        CREATE TABLE source (name VARCHAR(50));
        CREATE TABLE target (name VARCHAR(50));

        INSERT INTO target WITH (TABLOCK) (name)
        SELECT name FROM source;
        """
        holder(sql=sql, dialect=DIALECT)
    assert e.value.args[0].startswith("Expected CTE to have alias.")


def test__insert_select_derived_table(holder):
    sql = """
    CREATE TABLE source (name VARCHAR(50));
    CREATE TABLE target (name VARCHAR(50));

    INSERT INTO target (name)
    SELECT x.name FROM (SELECT name FROM source) AS x;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.paths == [["column[master.dbo.source.name]", "column[master.dbo.target.name]"]]
    assert len(h.edges) == 1


def test__insert_bracketed_identifiers(holder):
    sql = """
    CREATE TABLE [dbo].[source] ([name] VARCHAR(50));
    CREATE TABLE [dbo].[target] ([name] VARCHAR(50));

    INSERT INTO [dbo].[target] ([name])
    SELECT [name] FROM [dbo].[source];
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.paths == [["column[master.dbo.source.name]", "column[master.dbo.target.name]"]]
    assert len(h.edges) == 1


def test__insert_select_cross_apply(holder):
    sql = """
    CREATE TABLE source (id INT, name VARCHAR(50));
    CREATE TABLE lookup (code VARCHAR(10));
    CREATE TABLE target (code VARCHAR(10));

    INSERT INTO target (code)
    SELECT l.code FROM source s
    CROSS APPLY (SELECT code FROM lookup) AS l;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.paths == [["column[master.dbo.lookup.code]", "column[l.code]", "column[master.dbo.target.code]"]]
    assert len(h.edges) == 2


def test__insert_values_default_keyword(holder):
    sql = """
    CREATE TABLE target (id INT DEFAULT 0, name VARCHAR(50));

    INSERT INTO target (id, name) VALUES (DEFAULT, 'Carol');
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.paths == [
        ["literal[0]", "column[master.dbo.target.id]"],
        ['literal["Carol"]', "column[master.dbo.target.name]"],
    ]
    assert len(h.edges) == 2


def test__insert_select_where_exists(holder):
    sql = """
    CREATE TABLE source (id INT, name VARCHAR(50));
    CREATE TABLE lookup (id INT);
    CREATE TABLE target (name VARCHAR(50));

    INSERT INTO target (name)
    SELECT s.name FROM source s
    WHERE EXISTS (SELECT 1 FROM lookup l WHERE l.id = s.id);
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.paths == [["column[master.dbo.source.name]", "column[master.dbo.target.name]"]]
    assert len(h.edges) == 1


def test__insert_select_distinct(holder):
    sql = """
    CREATE TABLE source (name VARCHAR(50));
    CREATE TABLE target (name VARCHAR(50));

    INSERT INTO target (name)
    SELECT DISTINCT name FROM source;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.paths == [["column[master.dbo.source.name]", "column[master.dbo.target.name]"]]
    assert len(h.edges) == 1


def test__insert_top_before_into(holder):
    with pytest.raises(sqlglot.errors.ParseError) as e:
        sql = """
        CREATE TABLE source (name VARCHAR(50));
        CREATE TABLE target (name VARCHAR(50));

        INSERT TOP (5) INTO target (name)
        SELECT name FROM source;
        """
        holder(sql=sql, dialect=DIALECT)
    assert e.value.args[0].startswith("Invalid expression / Unexpected token.")


def test__insert_select_offset_fetch(holder):
    sql = """
    CREATE TABLE source (name VARCHAR(50));
    CREATE TABLE target (name VARCHAR(50));

    INSERT INTO target (name)
    SELECT name FROM source
    ORDER BY name
    OFFSET 0 ROWS FETCH NEXT 10 ROWS ONLY;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.paths == [["column[master.dbo.source.name]", "column[master.dbo.target.name]"]]
    assert len(h.edges) == 1


def test__insert_unicode_literal(holder):
    sql = """
    CREATE TABLE target (name NVARCHAR(50));

    INSERT INTO target (name)
    SELECT N'Alice';
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.paths == [['literal["Alice"]', "column[master.dbo.target.name]"]]
    assert h.nodes_full == [
        'literal[name="Alice" type=UNKNOWN position=[query_depth=0 query_width=0 statement=1 select=0]]',
        "column[name=name type=VARCHAR(50) properties=[kind=table table=target schema=dbo catalog=master]]",
    ]
    assert len(h.edges) == 1


def test__insert_into_cte_by_name(holder):
    sql = """
    CREATE TABLE t2 (id INT, val INT);
    WITH c AS (SELECT id, val FROM t2) INSERT INTO c (id, val) VALUES (1, 10);
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.paths == [
        ["literal[1]", "column[c.id]", "column[master.dbo.t2.id]"],
        ["literal[10]", "column[c.val]", "column[master.dbo.t2.val]"],
    ]


def test__insert_into_cte_select_from_table(holder):
    sql = """
    CREATE TABLE t2 (id INT, val INT);
    CREATE TABLE t3 (id INT, val INT);

    WITH c AS (SELECT id, val FROM t2) INSERT INTO c (id, val) SELECT id, val FROM t3;
    """
    h = holder(sql=sql, dialect=DIALECT)
    assert (
        h.holders[2].transformed.statement.sql(dialect=DIALECT)
        == "WITH c AS (SELECT t2.id AS id, t2.val AS val FROM master.dbo.t2 AS t2) "
        "INSERT INTO c (id, val) SELECT t3.id AS id, t3.val AS val FROM master.dbo.t3 AS t3"
    )

    assert h.paths == [
        ["column[master.dbo.t3.id]", "column[c.id]", "column[master.dbo.t2.id]"],
        ["column[master.dbo.t3.val]", "column[c.val]", "column[master.dbo.t2.val]"],
    ]
    assert h.nodes_full == [
        "column[name=id type=INT properties=[kind=cte table=c] position=[statement=2]]",
        "column[name=val type=INT properties=[kind=cte table=c] position=[statement=2]]",
        "column[name=id type=INT properties=[kind=table table=t2 schema=dbo catalog=master]]",
        "column[name=val type=INT properties=[kind=table table=t2 schema=dbo catalog=master]]",
        "column[name=id type=INT properties=[kind=table table=t3 schema=dbo catalog=master]]",
        "column[name=val type=INT properties=[kind=table table=t3 schema=dbo catalog=master]]",
    ]
    assert len(h.edges) == 4


def test__insert_select_from_cte(holder):
    sql = """
    CREATE TABLE t2 (id INT, val INT);
    CREATE TABLE t3 (id INT, val INT);

    WITH c AS (SELECT id, val FROM t2) INSERT INTO t3 (id, val) SELECT id, val FROM c;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.paths == [
        ["column[master.dbo.t2.id]", "column[c.id]", "column[master.dbo.t3.id]"],
        ["column[master.dbo.t2.val]", "column[c.val]", "column[master.dbo.t3.val]"],
    ]
    assert len(h.edges) == 4


def test__insert_select_from_chained_ctes(holder):
    sql = """
    CREATE TABLE t1 (id INT);
    CREATE TABLE t2 (id INT);

    WITH a AS (SELECT id FROM t1), b AS (SELECT id FROM a) INSERT INTO t2 (id) SELECT id FROM b;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.paths == [["column[master.dbo.t1.id]", "column[a.id]", "column[b.id]", "column[master.dbo.t2.id]"]]
    assert len(h.edges) == 3


def test__insert_output_nested_in_insert(holder):
    with pytest.raises(sqlglot.errors.ParseError) as e:
        sql = """
        CREATE TABLE t1 (id INT, val INT);
        CREATE TABLE t2 (id INT);

        INSERT INTO t2 (id)
        SELECT x.id FROM (INSERT INTO t1 (id, val) OUTPUT inserted.id VALUES (3, 30)) AS x;
        """
        holder(sql=sql, dialect=DIALECT)
    assert e.value.args[0].startswith("Expected table name but got")


def test__insert_output_inserted_star(holder):
    sql = """
    CREATE TABLE t1 (id INT, val INT);
    CREATE TABLE t2 (id INT, val INT);
    INSERT INTO t1 (id, val) OUTPUT inserted.* INTO t2 (id, val) VALUES (2, 1);
    """
    h = holder(sql=sql, dialect=DIALECT)
    assert h.holders[2].transformed.statement.sql(dialect=DIALECT) == (
        "INSERT INTO master.dbo.t1 (id, val) "
        "OUTPUT inserted.id, inserted.val INTO T2(id, val) "
        "SELECT 2 AS id, 1 AS val"
    )
    assert h.paths == [
        ["literal[2]", "column[master.dbo.t1.id]", "column[master.dbo.t2.id]"],
        ["literal[1]", "column[master.dbo.t1.val]", "column[master.dbo.t2.val]"],
    ]


def test__insert_into_write_cte_from_read_cte(holder):
    sql = """
    CREATE TABLE t2 (id INT, val INT);
    CREATE TABLE t3 (id INT, val INT);

    WITH r AS (SELECT id, val FROM t2), w AS (SELECT id, val FROM r) INSERT INTO w (id, val) SELECT id, val FROM t3;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.paths == [
        ["column[master.dbo.t3.id]", "column[w.id]", "column[r.id]", "column[master.dbo.t2.id]"],
        ["column[master.dbo.t3.val]", "column[w.val]", "column[r.val]", "column[master.dbo.t2.val]"],
    ]
    assert len(h.edges) == 6


def test__insert_into_cte_select_from_read_cte(holder):
    sql = """
    CREATE TABLE t2 (id INT, val INT);
    CREATE TABLE t3 (id INT, val INT);

    WITH r AS (SELECT id, val FROM t2), w AS (SELECT id, val FROM t3) INSERT INTO w (id, val) SELECT id, val FROM r;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.paths == [
        ["column[master.dbo.t2.id]", "column[r.id]", "column[w.id]", "column[master.dbo.t3.id]"],
        ["column[master.dbo.t2.val]", "column[r.val]", "column[w.val]", "column[master.dbo.t3.val]"],
    ]
    assert len(h.edges) == 6


def test__insert_through_cte_named_like_its_source_table(holder):
    sql = """
    CREATE TABLE t (a INT, b INT);
    WITH t AS (SELECT * FROM t) INSERT INTO t (a, b) VALUES (1, 2);
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.holders[-1].transformed.statement.sql(dialect=DIALECT) == (
        "WITH t AS (SELECT t.a AS a, t.b AS b FROM master.dbo.t AS t) INSERT INTO t (a, b) SELECT 1 AS a, 2 AS b"
    )
    assert h.paths == [
        ["literal[1]", "column[t.a]", "column[master.dbo.t.a]"],
        ["literal[2]", "column[t.b]", "column[master.dbo.t.b]"],
    ]
