import os
import sys

import pytest
import sqlglot

from tests.new_fixtures import holder as holder

sys.path.append(os.path.join(os.path.dirname(__file__), "..", "..", ".."))

DIALECT = "tsql"


def test__insert_output_into(holder):
    sql = """
    CREATE TABLE source (name VARCHAR(50));
    CREATE TABLE target (name VARCHAR(50));
    CREATE TABLE audit_log (name VARCHAR(50));

    INSERT INTO target (name)
    OUTPUT inserted.name INTO audit_log (name)
    SELECT name FROM source;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.paths == [
        ["column[master.dbo.source.name]", "column[master.dbo.target.name]", "column[master.dbo.audit_log.name]"],
    ]
    assert len(h.edges) == 2


def test__delete_output_into(holder):
    sql = """
    CREATE TABLE target (name VARCHAR(50));
    CREATE TABLE audit_log (name VARCHAR(50));

    DELETE FROM target
    OUTPUT deleted.name INTO audit_log (name);
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.paths == [["column[master.dbo.target.name]", "column[master.dbo.audit_log.name]"]]
    assert len(h.edges) == 1


def test__update_output_into(holder):
    sql = """
    CREATE TABLE source (name VARCHAR(50));
    CREATE TABLE target (name VARCHAR(50));
    CREATE TABLE audit_log (old_name VARCHAR(50), new_name VARCHAR(50));

    UPDATE target
    SET name = s.name
    OUTPUT deleted.name, inserted.name INTO audit_log (old_name, new_name)
    FROM source s
    WHERE target.name = s.name;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.paths == [
        ["column[master.dbo.source.name]", "column[master.dbo.target.name]", "column[master.dbo.audit_log.new_name]"],
        ["column[master.dbo.source.name]", "column[master.dbo.target.name]", "column[master.dbo.audit_log.old_name]"],
    ]
    assert len(h.edges) == 3


def test__insert_into_temp_table(holder):
    sql = """
    CREATE TABLE source (name VARCHAR(50));
    CREATE TABLE #staging (name VARCHAR(50));

    INSERT INTO #staging (name)
    SELECT name FROM source;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.paths == [["column[master.dbo.source.name]", "column[tempdb.dbo.#staging.name]"]]
    assert len(h.edges) == 1


def test__insert_from_select_into_temp_table(holder):
    sql = """
    CREATE TABLE source (name VARCHAR(50));
    CREATE TABLE target (name VARCHAR(50));

    SELECT name INTO #stage FROM source;

    INSERT INTO target (name)
    SELECT name FROM #stage;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.paths == [
        ["column[master.dbo.source.name]", "column[tempdb.dbo.#stage.name]", "column[master.dbo.target.name]"],
    ]
    assert len(h.edges) == 2


def test__select_into_tempdb_single_dot_local_temp_table(holder):
    sql = """
    CREATE TABLE source (name VARCHAR(50));

    SELECT name INTO tempdb.#X FROM source;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.paths == [["column[master.dbo.source.name]", "column[tempdb.dbo.#x.name]"]]
    assert len(h.nodes) == 2
    assert len(h.edges) == 1


# def test__insert_into_table_variable(holder):
#     sql = """
#     DECLARE @names TABLE (name VARCHAR(50));
#     CREATE TABLE source (name VARCHAR(50));
#
#     INSERT INTO @names (name)
#     SELECT name FROM source;
#     """
#     h = holder(sql=sql, dialect=DIALECT)
#
#     assert h.paths == [["column[master.dbo.source.name]", "column[@names.name]"]]
#     assert len(h.edges) == 1


def test__insert_into_global_temp_table(holder):
    sql = """
    CREATE TABLE source (name VARCHAR(50));
    CREATE TABLE ##global (name VARCHAR(50));

    INSERT INTO ##global (name)
    SELECT name FROM source;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.paths == [["column[master.dbo.source.name]", "column[tempdb.dbo.##global.name]"]]
    assert len(h.edges) == 1


def test__insert_into_tempdb_table_and_global_temp_table_are_distinct(holder):
    sql = """
    CREATE TABLE source (name VARCHAR(50));
    CREATE TABLE tempdb.dbo.MyTable (name VARCHAR(50));
    CREATE TABLE tempdb.dbo.##MyTempTable (name VARCHAR(50));

    INSERT INTO tempdb.dbo.MyTable (name)
    SELECT name FROM source;

    INSERT INTO tempdb.dbo.##MyTempTable (name)
    SELECT name FROM source;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.paths == [
        ["column[master.dbo.source.name]", "column[tempdb.dbo.##mytemptable.name]"],
        ["column[master.dbo.source.name]", "column[tempdb.dbo.mytable.name]"],
    ]
    assert len(h.nodes) == 3
    assert len(h.edges) == 2


def test__temp_table_and_regular_table_with_same_name_are_distinct(holder):
    sql = """
    CREATE TABLE source (name VARCHAR(50));
    CREATE TABLE dbo.SameName (name VARCHAR(50));
    CREATE TABLE #SameName (name VARCHAR(50));

    INSERT INTO dbo.SameName (name)
    SELECT name FROM source;

    INSERT INTO #SameName (name)
    SELECT name FROM source;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.paths == [
        ["column[master.dbo.source.name]", "column[tempdb.dbo.#samename.name]"],
        ["column[master.dbo.source.name]", "column[master.dbo.samename.name]"],
    ]
    assert len(h.nodes) == 3
    assert len(h.edges) == 2


def test__local_table_and_tempdb_table_with_same_name_are_distinct(holder):
    sql = """
    CREATE TABLE source (name VARCHAR(50));
    CREATE TABLE MyTable (name VARCHAR(50));
    CREATE TABLE tempdb.dbo.MyTable (name VARCHAR(50));

    INSERT INTO MyTable (name)
    SELECT name FROM source;

    INSERT INTO tempdb.dbo.MyTable (name)
    SELECT name FROM source;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.paths == [
        ["column[master.dbo.source.name]", "column[master.dbo.mytable.name]"],
        ["column[master.dbo.source.name]", "column[tempdb.dbo.mytable.name]"],
    ]
    assert len(h.nodes) == 3
    assert len(h.edges) == 2


def test__insert_into_tempdb_double_dot_local_temp_table(holder):
    sql = """
    CREATE TABLE source (name VARCHAR(50));
    CREATE TABLE tempdb..#MyTable (name VARCHAR(50));

    INSERT INTO tempdb..#MyTable (name)
    SELECT name FROM source;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.paths == [["column[master.dbo.source.name]", "column[tempdb.dbo.#mytable.name]"]]
    assert len(h.edges) == 1


def test__insert_into_tempdb_single_dot_local_temp_table(holder):
    sql = """
    CREATE TABLE source (name VARCHAR(50));
    CREATE TABLE tempdb.#MyTable (name VARCHAR(50));

    INSERT INTO tempdb.#MyTable (name)
    SELECT name FROM source;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.paths == [["column[master.dbo.source.name]", "column[tempdb.dbo.#mytable.name]"]]
    assert len(h.edges) == 1


def test__insert_into_bracketed_tempdb_local_temp_table(holder):
    sql = """
    CREATE TABLE source (name VARCHAR(50));
    CREATE TABLE [tempdb].[dbo].[#MyTable] (name VARCHAR(50));

    INSERT INTO [tempdb].[dbo].[#MyTable] (name)
    SELECT name FROM source;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.paths == [["column[master.dbo.source.name]", "column[tempdb.dbo.#mytable.name]"]]
    assert len(h.nodes) == 2
    assert len(h.edges) == 1


def test__insert_into_bare_and_double_dot_local_temp_table_are_same(holder):
    sql = """
    CREATE TABLE source (name VARCHAR(50));
    CREATE TABLE #MyTable (name VARCHAR(50));

    INSERT INTO tempdb..#MyTable (name)
    SELECT name FROM source;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.paths == [
        ["column[master.dbo.source.name]", "column[tempdb.dbo.#mytable.name]"],
    ]
    assert len(h.nodes) == 2
    assert len(h.edges) == 1


def test__insert_into_tempdb_double_dot_global_temp_table(holder):
    sql = """
    CREATE TABLE source (name VARCHAR(50));
    CREATE TABLE tempdb..##MyGlobal (name VARCHAR(50));

    INSERT INTO tempdb..##MyGlobal (name)
    SELECT name FROM source;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.paths == [["column[master.dbo.source.name]", "column[tempdb.dbo.##myglobal.name]"]]
    assert len(h.nodes) == 2
    assert len(h.edges) == 1


def test__insert_output_into_table_variable(holder):
    with pytest.raises(sqlglot.errors.ParseError) as e:
        sql = """
        CREATE TABLE source (name VARCHAR(50));
        CREATE TABLE target (name VARCHAR(50));
        DECLARE @audit TABLE (name VARCHAR(50));

        INSERT INTO target (name)
        OUTPUT inserted.name INTO @audit (name)
        SELECT name FROM source;
        """
        holder(sql=sql, dialect=DIALECT)
    assert e.value.args[0].startswith("Expecting ).")
