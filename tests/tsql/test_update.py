import os
import sys

import pytest
import sqlglot

from tests.new_fixtures import holder as holder

sys.path.append(os.path.join(os.path.dirname(__file__), "..", "..", ".."))

DIALECT = "tsql"


def test__update_from_join(holder):
    sql = """
    CREATE TABLE t1 (id INT, val INT);
    CREATE TABLE t2 (id INT, val INT);
    UPDATE t1 SET t1.val = t2.val FROM t1 INNER JOIN t2 ON t1.id = t2.id;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.paths == [["column[master.dbo.t2.val]", "column[master.dbo.t1.val]"]]


def test__update_top_fails(holder):
    with pytest.raises(sqlglot.errors.ParseError) as e:
        sql = """
        CREATE TABLE t1 (id INT, val INT);
        UPDATE TOP (10) t1 SET val = 5;
        """
        h = holder(sql=sql, dialect=DIALECT)
        assert h.paths == []
    assert e.value.args[0].startswith("Invalid expression / Unexpected token")


def test__update_compound_assignment_fails(holder):
    with pytest.raises(sqlglot.errors.ParseError) as e:
        sql = """
        CREATE TABLE t1 (id INT, val INT);
        UPDATE t1 SET val += 1;
        """
        h = holder(sql=sql, dialect=DIALECT)
        assert h.paths == []
    assert e.value.args[0].startswith("Required keyword: 'expression' missing")


def test__update_with_table_hint(holder):
    sql = """
    CREATE TABLE t1 (id INT, val INT);
    CREATE TABLE t2 (id INT, val INT);
    UPDATE t1 WITH (ROWLOCK) SET val = t2.val FROM t2 WHERE t1.id = t2.id;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.paths == [["column[master.dbo.t2.val]", "column[master.dbo.t1.val]"]]


def test__update_output_into(holder):
    sql = """
    CREATE TABLE t1 (id INT, val INT);
    CREATE TABLE t2 (id INT, val INT);
    UPDATE t1 SET val = 1 OUTPUT inserted.id, deleted.val INTO t2 (id, val) WHERE id = 1;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.paths == [
        ["literal[1]", "column[master.dbo.t1.val]", "column[master.dbo.t2.val]"],
        ["column[master.dbo.t1.id]", "column[master.dbo.t2.id]"],
    ]


def test__update_statistics_unsupported(holder):
    sql = """
    CREATE TABLE t1 (id INT, val INT);
    UPDATE STATISTICS t1 WITH FULLSCAN;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.paths == []
    assert len(h.lineage.collected_queries.unsupported) == 1


def test__update_with_cte(holder):
    sql = """
    CREATE TABLE t1 (id INT, val INT);
    CREATE TABLE t2 (id INT, val INT);
    WITH c AS (SELECT id, val FROM t2) UPDATE t1 SET val = c.val FROM c WHERE t1.id = c.id;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.paths == [["column[master.dbo.t2.val]", "column[c.val]", "column[master.dbo.t1.val]"]]


def test__update_cross_apply(holder):
    sql = """
    CREATE TABLE t1 (id INT, val INT);
    CREATE TABLE t2 (id INT, val INT);
    UPDATE t1 SET val = x.v FROM t1 CROSS APPLY (SELECT MAX(t2.val) AS v FROM t2 WHERE t2.id = t1.id) x;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.paths == [["column[master.dbo.t2.val]", "function[MAX]", "column[x.v]", "column[master.dbo.t1.val]"]]


def test__update_derived_table(holder):
    sql = """
    CREATE TABLE t1 (id INT, val INT);
    CREATE TABLE t2 (id INT, val INT);
    UPDATE t1 SET val = d.mx FROM t1 JOIN (SELECT id, MAX(val) AS mx FROM t2 GROUP BY id) d ON t1.id = d.id;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.paths == [["column[master.dbo.t2.val]", "function[MAX]", "column[d.mx]", "column[master.dbo.t1.val]"]]


def test__update_case_expression(holder):
    sql = """
    CREATE TABLE t1 (id INT, val INT);
    CREATE TABLE t2 (id INT, val INT);
    UPDATE t1 SET val = CASE WHEN t1.id > 1 THEN t2.val ELSE 0 END FROM t1 JOIN t2 ON t1.id = t2.id;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.paths == [
        ["literal[0]", "column[master.dbo.t1.val]"],
        ["column[master.dbo.t2.val]", "column[master.dbo.t1.val]"],
    ]


def test__update_set_default(holder):
    sql = """
    CREATE TABLE t1 (id INT, val INT);
    UPDATE t1 SET val = DEFAULT;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.paths == [["null[NULL]", "column[master.dbo.t1.val]"]]


def test__update_iif_from_join(holder):
    sql = """
    CREATE TABLE t1 (id INT, val INT);
    CREATE TABLE t2 (id INT, val INT);
    UPDATE t1 SET val = IIF(t2.val > 0, t2.val, 0) FROM t1 JOIN t2 ON t1.id = t2.id;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.paths == [
        ["column[master.dbo.t2.val]", "function[CASE WHEN  THEN  END]", "column[master.dbo.t1.val]"],
        ["column[master.dbo.t2.val]", "function[GT]", "function[CASE WHEN  THEN  END]", "column[master.dbo.t1.val]"],
        ["literal[0]", "function[GT]", "function[CASE WHEN  THEN  END]", "column[master.dbo.t1.val]"],
        ["literal[0]", "function[CASE WHEN  THEN  END]", "column[master.dbo.t1.val]"],
    ]


def test__update_multiple_columns_with_cast(holder):
    sql = """
    CREATE TABLE t1 (id INT, val INT, name VARCHAR(50));
    CREATE TABLE t2 (id INT, val INT);
    UPDATE t1 SET val = t2.val, name = CAST(t2.id AS VARCHAR(50)) FROM t1 JOIN t2 ON t1.id = t2.id;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.paths == [
        ["column[master.dbo.t2.val]", "column[master.dbo.t1.val]"],
        ["column[master.dbo.t2.id]", "function[CAST]", "column[master.dbo.t1.name]"],
    ]


def test__update_join_with_nolock_hint(holder):
    sql = """
    CREATE TABLE t1 (id INT, val INT);
    CREATE TABLE t2 (id INT, val INT);
    UPDATE t1 SET val = t2.val FROM t1 JOIN t2 WITH (NOLOCK) ON t1.id = t2.id;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.paths == [["column[master.dbo.t2.val]", "column[master.dbo.t1.val]"]]


def test__update_tablock_holdlock_hint(holder):
    sql = """
    CREATE TABLE t1 (id INT, val INT);
    UPDATE t1 WITH (TABLOCK, HOLDLOCK) SET val = 3 WHERE id = 1;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.paths == [["literal[3]", "column[master.dbo.t1.val]"]]


def test__update_option_clause(holder):
    sql = """
    CREATE TABLE t1 (id INT, val INT);
    CREATE TABLE t2 (id INT, val INT);
    UPDATE t1 SET val = t2.val FROM t1 JOIN t2 ON t1.id = t2.id OPTION (MAXDOP 1);
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.paths == [["column[master.dbo.t2.val]", "column[master.dbo.t1.val]"]]


def test__update_output_with_column_aliases(holder):
    sql = """
    CREATE TABLE t1 (id INT, val INT);
    CREATE TABLE t2 (id INT, val INT);
    UPDATE t1 SET val = 1 OUTPUT deleted.val AS old_val, inserted.val AS new_val INTO t2 (val, id) WHERE id = 1;
    """
    h = holder(sql=sql, dialect=DIALECT)
    assert h.holders[2].transformed.statement.sql(dialect=DIALECT) == (
        "INSERT INTO master.dbo.t1 (val) "
        "OUTPUT deleted.val AS old_val, inserted.val AS new_val INTO T2(val, id) "
        "SELECT 1 AS val FROM master.dbo.t1 AS t1"
    )

    assert h.paths == [
        ["literal[1]", "column[master.dbo.t1.val]", "column[master.dbo.t2.id]"],
        ["literal[1]", "column[master.dbo.t1.val]", "column[master.dbo.t2.val]"],
    ]


def test__update_top_percent_fails(holder):
    with pytest.raises(sqlglot.errors.ParseError) as e:
        sql = """
        CREATE TABLE t1 (id INT, val INT);
        UPDATE TOP (10) PERCENT t1 SET val = 1;
        """
        h = holder(sql=sql, dialect=DIALECT)
        assert h.paths == []
    assert e.value.args[0].startswith("Invalid expression / Unexpected token")


def test__update_where_current_of_cursor_fails(holder):
    with pytest.raises(sqlglot.errors.ParseError) as e:
        sql = """
        CREATE TABLE t1 (id INT, val INT);
        UPDATE t1 SET val = 2 WHERE CURRENT OF cur1;
        """
        h = holder(sql=sql, dialect=DIALECT)
        assert h.paths == []
    assert e.value.args[0].startswith("Invalid expression / Unexpected token")


def test__update_updlock_readpast_hint(holder):
    sql = """
    CREATE TABLE t1 (id INT, val INT);
    CREATE TABLE t2 (id INT, val INT);
    UPDATE t1 WITH (UPDLOCK, READPAST) SET val = t2.val FROM t2 WHERE t1.id = t2.id;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.paths == [["column[master.dbo.t2.val]", "column[master.dbo.t1.val]"]]


def test__update_index_hint_in_from(holder):
    sql = """
    CREATE TABLE t1 (id INT, val INT);
    UPDATE t1 SET val = 2 FROM dbo.t1 AS t1 WITH (INDEX(0)) WHERE t1.id = 1;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.paths == [["literal[2]", "column[master.dbo.t1.val]"]]


def test__update_try_convert(holder):
    sql = """
    CREATE TABLE t1 (id INT, val INT);
    CREATE TABLE t2 (id INT, val INT);
    UPDATE t1 SET val = TRY_CONVERT(INT, t2.val) FROM t1 JOIN t2 ON t1.id = t2.id;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.paths == [["column[master.dbo.t2.val]", "function[CONVERT]", "column[master.dbo.t1.val]"]]


def test__update_isnull_from_join(holder):
    sql = """
    CREATE TABLE t1 (id INT, val INT);
    CREATE TABLE t2 (id INT, val INT);
    UPDATE t1 SET val = ISNULL(t2.val, 0) FROM t1 JOIN t2 ON t1.id = t2.id;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.paths == [
        ["column[master.dbo.t2.val]", "function[COALESCE]", "column[master.dbo.t1.val]"],
        ["literal[0]", "function[COALESCE]", "column[master.dbo.t1.val]"],
    ]


def test__update_string_concat_literal(holder):
    sql = """
    CREATE TABLE t1 (id INT, name VARCHAR(50));
    CREATE TABLE t2 (id INT, name VARCHAR(50));
    UPDATE t1 SET name = t2.name + '_x' FROM t1 JOIN t2 ON t1.id = t2.id;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.paths == [
        ["column[master.dbo.t2.name]", "function[CONCAT]", "column[master.dbo.t1.name]"],
        ['literal["_x"]', "function[CONCAT]", "column[master.dbo.t1.name]"],
    ]


def test__update_left_outer_join(holder):
    sql = """
    CREATE TABLE t1 (id INT, val INT);
    CREATE TABLE t2 (id INT, val INT);
    UPDATE t1 SET val = t2.val FROM t1 LEFT OUTER JOIN t2 ON t1.id = t2.id;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.paths == [["column[master.dbo.t2.val]", "column[master.dbo.t1.val]"]]


def test__update_outer_apply(holder):
    sql = """
    CREATE TABLE t1 (id INT, val INT);
    CREATE TABLE t2 (id INT, val INT);
    UPDATE t1 SET val = x.v FROM t1 OUTER APPLY (SELECT MAX(t2.val) AS v FROM t2 WHERE t2.id = t1.id) x;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.paths == [["column[master.dbo.t2.val]", "function[MAX]", "column[x.v]", "column[master.dbo.t1.val]"]]


def test__update_bracketed_identifiers(holder):
    sql = """
    CREATE TABLE t1 (id INT, val INT);
    CREATE TABLE t2 (id INT, val INT);
    UPDATE [t1] SET [val] = [t2].[val] FROM [t1] INNER JOIN [t2] ON [t1].[id] = [t2].[id];
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.paths == [["column[master.dbo.t2.val]", "column[master.dbo.t1.val]"]]


def test__update_convert_with_style(holder):
    sql = """
    CREATE TABLE t1 (id INT, val INT, name VARCHAR(50));
    CREATE TABLE t2 (id INT, val INT);
    UPDATE t1 SET name = CONVERT(VARCHAR(50), t2.val, 1) FROM t1 JOIN t2 ON t1.id = t2.id;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.paths == [
        ["column[master.dbo.t2.val]", "function[CONVERT]", "column[master.dbo.t1.name]"],
        ["literal[1]", "function[CONVERT]", "column[master.dbo.t1.name]"],
    ]


def test__update_comma_join(holder):
    sql = """
    CREATE TABLE t1 (id INT, val INT);
    CREATE TABLE t2 (id INT, val INT);
    UPDATE t1 SET val = t2.val FROM t2, t1 WHERE t1.id = t2.id;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.paths == [["column[master.dbo.t2.val]", "column[master.dbo.t1.val]"]]


def test__update_output_deleted_star(holder):
    sql = """
    CREATE TABLE t1 (id INT, val INT);
    CREATE TABLE t2 (id INT, val INT);
    UPDATE t1 SET val = 1 OUTPUT deleted.* INTO t2 (id, val) WHERE id = 1;
    """
    h = holder(sql=sql, dialect=DIALECT)
    assert h.holders[2].transformed.statement.sql(dialect=DIALECT) == (
        "INSERT INTO master.dbo.t1 (val) OUTPUT deleted.id, deleted.val INTO T2(id, val) "
        "SELECT 1 AS val FROM master.dbo.t1 AS t1"
    )
    assert h.paths == [
        ["literal[1]", "column[master.dbo.t1.val]", "column[master.dbo.t2.val]"],
        ["column[master.dbo.t1.id]", "column[master.dbo.t2.id]"],
    ]


def test__update_output_inserted_star(holder):
    sql = """
    CREATE TABLE t1 (id INT, val INT);
    CREATE TABLE t2 (id INT, val INT);
    UPDATE t1 SET id = 2, val = 1 OUTPUT inserted.* INTO t2 (id, val) WHERE id = 1;
    """
    h = holder(sql=sql, dialect=DIALECT)
    assert h.holders[2].transformed.statement.sql(dialect=DIALECT) == (
        "INSERT INTO master.dbo.t1 (id, val) "
        "OUTPUT inserted.id, inserted.val INTO T2(id, val) "
        "SELECT 2 AS id, 1 AS val FROM master.dbo.t1 AS t1"
    )
    assert h.paths == [
        ["literal[2]", "column[master.dbo.t1.id]", "column[master.dbo.t2.id]"],
        ["literal[1]", "column[master.dbo.t1.val]", "column[master.dbo.t2.val]"],
    ]


# def test__update_output_into_table_variable(holder):
#     sql = """
#     CREATE TABLE t1 (id INT, val INT);
#     DECLARE @t TABLE (id INT, val INT);
#     UPDATE t1 SET val = 1 OUTPUT inserted.id, inserted.val INTO @t WHERE id = 1;
#     """
#     h = holder(sql=sql, dialect=DIALECT)
#
#     assert h.paths == [
#         ["literal[1]", "column[master.dbo.t1.val]", "column[@t.val]"],
#         ["column[master.dbo.t1.id]", "column[@t.id]"],
#     ]


# def test__update_variable_assignment(holder):
#     sql = """
#     CREATE TABLE t1 (id INT, val INT);
#     DECLARE @v INT;
#     UPDATE t1 SET @v = val;
#     """
#     h = holder(sql=sql, dialect=DIALECT)
#
#     assert h.paths == [["column[master.dbo.t1.val]", "variable[@v]"]]


def test__update_cte_by_name(holder):
    sql = """
    CREATE TABLE t2 (id INT, val INT);
    WITH c AS (SELECT id, val FROM t2) UPDATE c SET val = 5 WHERE id = 1;
    """
    h = holder(sql=sql, dialect=DIALECT)
    assert h.holders[1].transformed.statement.sql(dialect=DIALECT) == (
        "WITH c AS (SELECT t2.id AS id, t2.val AS val FROM master.dbo.t2 AS t2) "
        "INSERT INTO c (val) SELECT 5 AS val FROM c AS c"
    )

    assert h.paths == [["literal[5]", "column[c.val]", "column[master.dbo.t2.val]"]]


def test__update_write_partial(holder):
    sql = """
    CREATE TABLE Documents (DocumentID INT, Content NVARCHAR(MAX));
    UPDATE Documents SET Content.WRITE('Hello', 0, 5) WHERE DocumentID = 42;
    """
    h = holder(sql=sql, dialect=DIALECT)
    assert h.holders[1].transformed.statement.sql(dialect=DIALECT) == (
        "INSERT INTO master.dbo.documents (content) SELECT 'Hello' AS content FROM master.dbo.documents AS documents"
    )
    assert h.paths == [['literal["Hello"]', "column[master.dbo.documents.content]"]]


def test__update_output_nested_in_insert(holder):
    with pytest.raises(sqlglot.errors.ParseError) as e:
        sql = """
        CREATE TABLE t1 (id INT, val INT);
        CREATE TABLE t2 (id INT, v_old INT, v_new INT);

        INSERT INTO t2 (id, v_old, v_new)
        SELECT u.id, u.v_old, u.v_new
        FROM (UPDATE t1 SET val = 1 OUTPUT inserted.id AS id, deleted.val AS v_old, inserted.val AS v_new WHERE id = 1) AS u;
        """
        holder(sql=sql, dialect=DIALECT)
    assert e.value.args[0].startswith("Expecting )")


def test__update_through_cte_named_like_its_source_table(holder):
    sql = """
    CREATE TABLE t (a INT, b INT);
    WITH t AS (SELECT * FROM t) UPDATE t SET a = 1;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.holders[-1].transformed.statement.sql(dialect=DIALECT) == (
        "WITH t AS (SELECT t.a AS a, t.b AS b FROM master.dbo.t AS t) INSERT INTO t (a) SELECT 1 AS a FROM t AS t"
    )
    assert h.paths == [["literal[1]", "column[t.a]", "column[master.dbo.t.a]"]]
