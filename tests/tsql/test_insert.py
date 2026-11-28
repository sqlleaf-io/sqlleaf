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
        'literal[name="Alice" type=UNKNOWN position=[query_depth=0 query_width=0 statement=1 select=0 func_depth=0 func_arg=0]]',
        "column[name=name type=VARCHAR(50) properties=[kind=table table=target schema=dbo catalog=master]]",
    ]
    assert len(h.edges) == 1
