import os
import sys

import pytest
import sqlglot

from tests.new_fixtures import holder as holder

sys.path.append(os.path.join(os.path.dirname(__file__), "..", "..", ".."))

DIALECT = "tsql"


def test__expression_try_parse_using(holder):
    sql = """
    CREATE TABLE source (name VARCHAR(50));
    CREATE TABLE target (value INT);

    INSERT INTO target (value)
    SELECT TRY_PARSE(name AS INT USING 'en-US') FROM source;
    """
    with pytest.raises(sqlglot.errors.ParseError) as e:
        holder(sql=sql, dialect=DIALECT)
    assert e.value.args[0].startswith("Expecting )")


def test__expression_format_date(holder):
    sql = """
    CREATE TABLE source (created_at DATETIME);
    CREATE TABLE target (label NVARCHAR(200));

    INSERT INTO target (label)
    SELECT FORMAT(created_at, 'yyyy-MM-dd') FROM source;
    """
    h = holder(sql=sql, dialect=DIALECT)
    assert h.paths == [
        ["column[master.dbo.source.created_at]", "function[TIME_TO_STR]", "column[master.dbo.target.label]"],
        ['literal["%Y-%m-%d"]', "function[TIME_TO_STR]", "column[master.dbo.target.label]"],
    ]


def test__expression_bitwise_not(holder):
    sql = """
    CREATE TABLE source (id INT);
    CREATE TABLE target (value INT);

    INSERT INTO target (value)
    SELECT ~id FROM source;
    """
    h = holder(sql=sql, dialect=DIALECT)
    assert h.paths == [
        ["column[master.dbo.source.id]", "function[~]", "column[master.dbo.target.value]"],
    ]


def test__expression_eomonth(holder):
    sql = """
    CREATE TABLE source (created_at DATETIME);
    CREATE TABLE target (month_end DATE);

    INSERT INTO target (month_end)
    SELECT EOMONTH(created_at) FROM source;
    """
    h = holder(sql=sql, dialect=DIALECT)
    assert h.paths == [
        ["column[master.dbo.source.created_at]", "function[EOMONTH]", "column[master.dbo.target.month_end]"],
    ]


# def test__expression_table_variable_insert(holder):
#     sql = """
#     CREATE TABLE source (name NVARCHAR(50));
#
#     DECLARE @t TABLE (x NVARCHAR(50));
#     INSERT INTO @t (x)
#     SELECT name FROM source;
#     """
#     holder(sql=sql, dialect=DIALECT)


def test__expression_outer_apply_string_split(holder):
    sql = """
    CREATE TABLE source (name NVARCHAR(50));
    CREATE TABLE target (value NVARCHAR(50));

    INSERT INTO target (value)
    SELECT o.value FROM source OUTER APPLY STRING_SPLIT(source.name, ',') AS o;
    """
    h = holder(sql=sql, dialect=DIALECT)
    assert h.paths == [
        [
            "column[master.dbo.source.name]",
            "function[STRING_SPLIT]",
            "column[o.value]",
            "column[master.dbo.target.value]",
        ],
        ['literal[","]', "function[STRING_SPLIT]", "column[o.value]", "column[master.dbo.target.value]"],
    ]


def test__expression_rowcount_variable(holder):
    sql = """
    CREATE TABLE source (name NVARCHAR(50));
    CREATE TABLE target (value INT);

    DECLARE @n INT;
    SET @n = @@ROWCOUNT;
    INSERT INTO target (value)
    SELECT @n FROM source;
    """
    h = holder(sql=sql, dialect=DIALECT)
    assert h.paths == [
        ["function[@@ROWCOUNT]", "column[master.dbo.target.value]"],
    ]


def test__expression_datename_weekday(holder):
    sql = """
    CREATE TABLE source (created_at DATETIME);
    CREATE TABLE target (weekday NVARCHAR(20));

    INSERT INTO target (weekday)
    SELECT DATENAME(weekday, created_at) FROM source;
    """
    h = holder(sql=sql, dialect=DIALECT)
    assert h.paths == [
        [
            "column[master.dbo.source.created_at]",
            "function[CAST]",
            "function[TIME_TO_STR]",
            "column[master.dbo.target.weekday]",
        ],
        ['literal["%A"]', "function[TIME_TO_STR]", "column[master.dbo.target.weekday]"],
    ]


def test__expression_next_value_for(holder):
    sql = """
    CREATE SEQUENCE dbo.seq AS INT START WITH 1;
    CREATE TABLE target (id INT);

    INSERT INTO target (id)
    SELECT NEXT VALUE FOR dbo.seq;
    """
    h = holder(sql=sql, dialect=DIALECT)
    assert h.paths == [
        ["sequence[seq]", "column[master.dbo.target.id]"],
    ]


def test__expression_percentile_cont_window(holder):
    sql = """
    CREATE TABLE source (amount DECIMAL(10,2));
    CREATE TABLE target (median DECIMAL(10,2));

    INSERT INTO target (median)
    SELECT PERCENTILE_CONT(0.5) WITHIN GROUP (ORDER BY amount) OVER () FROM source;
    """
    h = holder(sql=sql, dialect=DIALECT)
    assert h.paths == [
        ["literal[0.5]", "function[PERCENTILE_CONT]", "column[master.dbo.target.median]"],
        ["column[master.dbo.source.amount]", "function[PERCENTILE_CONT]", "column[master.dbo.target.median]"],
    ]


def test__expression_parse_date_using(holder):
    sql = """
    CREATE TABLE source (name NVARCHAR(50));
    CREATE TABLE target (value DATE);

    INSERT INTO target (value)
    SELECT PARSE(name AS DATE USING 'en-US') FROM source;
    """
    with pytest.raises(sqlglot.errors.ParseError) as e:
        holder(sql=sql, dialect=DIALECT)
    assert e.value.args[0].startswith("Expecting )")


def test__expression_cross_apply_values(holder):
    sql = """
    CREATE TABLE source (name NVARCHAR(50), jsonblob NVARCHAR(MAX));
    CREATE TABLE target (x NVARCHAR(200));

    INSERT INTO target (x)
    SELECT v.x FROM source CROSS APPLY (VALUES (name), (jsonblob)) AS v(x);
    """
    h = holder(sql=sql, dialect=DIALECT)
    assert h.queries_transformed[2].statement.sql(dialect=DIALECT) == (
        "INSERT INTO master.dbo.target (x) SELECT v.x AS x FROM master.dbo.source AS source CROSS APPLY (SELECT source.name AS x UNION ALL SELECT source.jsonblob AS x) AS v(x)"
    )
    assert h.paths == [
        ["column[master.dbo.source.name]", "column[v.x]", "column[master.dbo.target.x]"],
        ["column[master.dbo.source.jsonblob]", "column[v.x]", "column[master.dbo.target.x]"],
    ]


# def test__expression_set_identity_insert_unsupported(holder):
#     sql = """
#     CREATE TABLE source (name NVARCHAR(50));
#     CREATE TABLE target (name NVARCHAR(50));
#
#     SET IDENTITY_INSERT target ON;
#     INSERT INTO target (name)
#     SELECT name FROM source;
#     """
#     h = holder(sql=sql, dialect=DIALECT)
#     assert len(h.lineage.collected_queries.unsupported) == 0
#     assert h.paths == [
#         ["column[master.dbo.source.name]", "column[master.dbo.target.name]"],
#     ]


# # TODO: test `SELECT IDENTITY(INT, 1, 1) FROM source INTO #tmp` as well
# def test__expression_identity_function_select_into(holder):
#     sql = """
#     SELECT IDENTITY(INT, 1, 1) AS rn INTO #tmp;
#     """
#     h = holder(sql=sql, dialect=DIALECT)
#     assert h.queries_transformed[0].statement.sql(dialect=DIALECT) == (
#         "SELECT * INTO tempdb.dbo.#tmp FROM (SELECT IDENTITY(INTEGER, 1, 1) AS rn) AS temp"
#     )
#     assert h.paths == [
#         ["literal[1]", "function[IDENTITY]", "column[tempdb.dbo.#tmp.rn]"],
#         ["literal[1]", "function[IDENTITY]", "column[tempdb.dbo.#tmp.rn]"],
#     ]


def test__expression_at_at_identity(holder):
    sql = """
    CREATE TABLE target (value DECIMAL(38,0));

    INSERT INTO target (value)
    SELECT @@IDENTITY;
    """
    h = holder(sql=sql, dialect=DIALECT)
    assert h.paths == [
        ["function[@@IDENTITY]", "column[master.dbo.target.value]"],
    ]


# def test__expression_for_xml_auto_subquery(holder):
#     sql = """
#     CREATE TABLE source (id INT, name NVARCHAR(50));
#     CREATE TABLE target (payload NVARCHAR(MAX));
#
#     INSERT INTO target (payload)
#     SELECT (SELECT id, name FROM source FOR XML AUTO);
#     """
#     h = holder(sql=sql, dialect=DIALECT)
#     assert h.paths == [
#         ["column[master.dbo.source.id]", "column[master.dbo.target.payload]"],
#         ["column[master.dbo.source.name]", "column[master.dbo.target.payload]"],
#     ]


def test__expression_throw_statement(holder):
    sql = """
    CREATE TABLE target (x NVARCHAR(200));

    THROW 50000, 'boom', 1;
    """
    with pytest.raises(sqlglot.errors.ParseError) as e:
        holder(sql=sql, dialect=DIALECT)
    assert e.value.args[0].startswith("Invalid expression / Unexpected token")


def test__expression_compound_assignment_operator(holder):
    sql = """
    CREATE TABLE source (id INT, name NVARCHAR(50), jsonblob NVARCHAR(MAX));
    CREATE TABLE target (value NVARCHAR(200));

    DECLARE @v NVARCHAR(50) = 'a';
    SET @v += 'b';
    INSERT INTO target (value)
    SELECT @v FROM source;
    """
    with pytest.raises(sqlglot.errors.ParseError) as e:
        holder(sql=sql, dialect=DIALECT)
    assert e.value.args[0].startswith("Required keyword: 'this' missing")


def test__expression_trancount_select(holder):
    sql = """
    CREATE TABLE source (name NVARCHAR(50));
    CREATE TABLE target (value INT);

    INSERT INTO target (value)
    SELECT @@TRANCOUNT FROM source;
    """
    h = holder(sql=sql, dialect=DIALECT)
    assert h.paths == [
        ["function[@@TRANCOUNT]", "column[master.dbo.target.value]"],
    ]


# TODO: qualify table function aliases (e.g. T-SQL automatically returns 'value' for unqualified GENERATE_SERIES)
def test__expression_generate_series_table_function(holder):
    sql = """
    CREATE TABLE target (value INT);

    INSERT INTO target (value)
    SELECT value FROM GENERATE_SERIES(1, 10) AS value;
    """
    h = holder(sql=sql, dialect=DIALECT)
    assert h.paths == [
        ["literal[1]", "series[]", "column[value.value]", "column[master.dbo.target.value]"],
        ["literal[10]", "series[]", "column[value.value]", "column[master.dbo.target.value]"],
    ]


def test__expression_cross_apply_generate_series(holder):
    sql = """
    CREATE TABLE source (id INT, name NVARCHAR(50));
    CREATE TABLE target (value INT);

    INSERT INTO target (value)
    SELECT g.value FROM source s
    CROSS APPLY GENERATE_SERIES(1, s.id) AS g;
    """
    h = holder(sql=sql, dialect=DIALECT)
    assert h.paths == [
        ["literal[1]", "series[]", "column[g.value]", "column[master.dbo.target.value]"],
        ["column[master.dbo.source.id]", "series[]", "column[g.value]", "column[master.dbo.target.value]"],
    ]


def test__expression_string_split_ordinal_apply(holder):
    sql = """
    CREATE TABLE source (id INT, name NVARCHAR(50));
    CREATE TABLE target (value NVARCHAR(200));

    INSERT INTO target (value)
    SELECT s.value FROM source x
    CROSS APPLY STRING_SPLIT(x.name, ',', 1) AS s;
    """
    h = holder(sql=sql, dialect=DIALECT)
    assert h.paths == [
        [
            "column[master.dbo.source.name]",
            "function[STRING_SPLIT]",
            "column[s.value]",
            "column[master.dbo.target.value]",
        ],
        ['literal[","]', "function[STRING_SPLIT]", "column[s.value]", "column[master.dbo.target.value]"],
        ["literal[1]", "function[STRING_SPLIT]", "column[s.value]", "column[master.dbo.target.value]"],
    ]


def test__expression_waitfor_delay(holder):
    sql = """
    WAITFOR DELAY '00:00:01';
    """
    with pytest.raises(sqlglot.errors.ParseError) as e:
        holder(sql=sql, dialect=DIALECT)
    assert e.value.args[0].startswith("Invalid expression / Unexpected token")


def test__expression_at_at_servername(holder):
    sql = """
    CREATE TABLE source (name NVARCHAR(50));
    CREATE TABLE target (value NVARCHAR(200));

    INSERT INTO target (value)
    SELECT @@SERVERNAME FROM source;
    """
    h = holder(sql=sql, dialect=DIALECT)
    assert h.paths == [
        ["function[@@SERVERNAME]", "column[master.dbo.target.value]"],
    ]


def test__expression_at_at_error_select(holder):
    sql = """
    CREATE TABLE source (name NVARCHAR(50));
    CREATE TABLE target (value INT);

    INSERT INTO target (value)
    SELECT @@ERROR FROM source;
    """
    h = holder(sql=sql, dialect=DIALECT)
    assert h.paths == [
        ["function[@@ERROR]", "column[master.dbo.target.value]"],
    ]
