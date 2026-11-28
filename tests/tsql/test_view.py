import os
import sys

import pytest

from tests.new_fixtures import holder as holder

sys.path.append(os.path.join(os.path.dirname(__file__), "..", "..", ".."))

DIALECT = "tsql"


def test__view_basic(holder):
    sql = """
    CREATE TABLE source (name VARCHAR(50));

    CREATE VIEW v AS SELECT name FROM source;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.paths == [["column[master.dbo.source.name]", "column[master.dbo.v.name]"]]
    assert len(h.edges) == 1


def test__view_with_schemabinding(holder):
    sql = """
    CREATE TABLE dbo.source (name VARCHAR(50));

    CREATE VIEW dbo.v WITH SCHEMABINDING AS
    SELECT name FROM dbo.source;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.paths == [["column[master.dbo.source.name]", "column[master.dbo.v.name]"]]
    assert len(h.edges) == 1


def test__view_with_check_option(holder):
    sql = """
    CREATE TABLE source (name VARCHAR(50));

    CREATE VIEW v AS
    SELECT name FROM source WHERE name IS NOT NULL
    WITH CHECK OPTION;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert len(h.lineage.collected_queries.unsupported) == 1
    assert h.paths == []
    assert len(h.edges) == 0


def test__view_with_encryption(holder):
    sql = """
    CREATE TABLE source (name VARCHAR(50));

    CREATE VIEW v WITH ENCRYPTION AS SELECT name FROM source;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.paths == [["column[master.dbo.source.name]", "column[master.dbo.v.name]"]]
    assert len(h.edges) == 1


def test__view_with_view_metadata(holder):
    sql = """
    CREATE TABLE source (name VARCHAR(50));

    CREATE VIEW v WITH VIEW_METADATA AS SELECT name FROM source;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.paths == [["column[master.dbo.source.name]", "column[master.dbo.v.name]"]]
    assert len(h.edges) == 1


def test__view_with_multiple_options(holder):
    sql = """
    CREATE TABLE dbo.source (name VARCHAR(50));

    CREATE VIEW dbo.v WITH ENCRYPTION, SCHEMABINDING AS
    SELECT name FROM dbo.source;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert len(h.lineage.collected_queries.unsupported) == 1
    assert h.paths == []
    assert len(h.edges) == 0


@pytest.mark.skip(reason="decide on duplicate edges vs stacked edges")
def test__view_create_or_alter(holder):
    sql = """
    CREATE TABLE source (name VARCHAR(50));

    CREATE OR ALTER VIEW v AS SELECT name FROM source;
    CREATE OR ALTER VIEW v AS SELECT name FROM source WHERE name IS NOT NULL;
    """
    h = holder(sql=sql, dialect=DIALECT)

    # TODO: determine if edges should be duplicated or a single edge with a stack
    #  This prevents duplicate path traversal
    assert h.paths == [["column[master.dbo.source.name]", "column[master.dbo.v.name]"]]
    assert len(h.edges) == 1


def test__view_with_column_list(holder):
    sql = """
    CREATE TABLE source (name VARCHAR(50));

    CREATE VIEW v (col_name) AS SELECT name FROM source;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.paths == [["column[master.dbo.source.name]", "column[master.dbo.v.col_name]"]]
    assert len(h.edges) == 1


def test__view_top_100_percent_order_by(holder):
    sql = """
    CREATE TABLE source (name VARCHAR(50));

    CREATE VIEW v AS
    SELECT TOP 100 PERCENT name FROM source ORDER BY name;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.paths == [["column[master.dbo.source.name]", "column[master.dbo.v.name]"]]
    assert len(h.edges) == 1


def test__view_bracketed_identifiers_with_spaces(holder):
    sql = """
    CREATE TABLE [raw orders] ([Order Name] VARCHAR(50));

    CREATE VIEW [sales report] AS
    SELECT [Order Name] AS [Order Label] FROM [dbo].[raw orders];
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.paths == [["column[master.dbo.'raw orders'.'order name']", "column[master.dbo.'sales report'.'order label']"]]
    assert h.nodes_full == [
        "column[name='order name' type=VARCHAR(50) properties=[kind=table table='raw orders' schema=dbo catalog=master]]",
        "column[name='order label' type=VARCHAR(50) properties=[kind=view table='sales report' schema=dbo catalog=master]]",
    ]
    assert len(h.edges) == 1


def test__view_in_non_default_schema(holder):
    sql = """
    CREATE SCHEMA sales;
    CREATE TABLE source (name VARCHAR(50));

    CREATE VIEW sales.v AS SELECT name FROM source;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.paths == [["column[master.dbo.source.name]", "column[master.sales.v.name]"]]
    assert len(h.edges) == 1


def test__view_select_star(holder):
    sql = """
    CREATE TABLE source (name VARCHAR(50));

    CREATE VIEW v AS SELECT * FROM source;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.paths == [["column[master.dbo.source.name]", "column[master.dbo.v.name]"]]
    assert len(h.edges) == 1


def test__view_partitioned_union_all(holder):
    sql = """
    CREATE TABLE source_2024 (name VARCHAR(50));
    CREATE TABLE source_2025 (name VARCHAR(50));

    CREATE VIEW v AS
    SELECT name FROM source_2024
    UNION ALL
    SELECT name FROM source_2025;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert len(h.paths) == 2
    assert ["column[master.dbo.source_2024.name]", "column[master.dbo.v.name]"] in h.paths
    assert ["column[master.dbo.source_2025.name]", "column[master.dbo.v.name]"] in h.paths
    assert len(h.edges) == 2


def test__view_with_cte(holder):
    sql = """
    CREATE TABLE source (name VARCHAR(50));

    CREATE VIEW v AS
    WITH c AS (SELECT name FROM source)
    SELECT name FROM c;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.paths == [["column[master.dbo.source.name]", "column[c.name]", "column[master.dbo.v.name]"]]
    assert len(h.edges) == 2


def test__view_on_view_chain(holder):
    sql = """
    CREATE TABLE source (name VARCHAR(50));

    CREATE VIEW v1 AS SELECT name FROM source;
    CREATE VIEW v2 AS SELECT name FROM v1;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.paths == [["column[master.dbo.source.name]", "column[master.dbo.v1.name]", "column[master.dbo.v2.name]"]]
    assert len(h.edges) == 2


def test__view_referenced_with_noexpand_hint(holder):
    sql = """
    CREATE TABLE source (name VARCHAR(50));

    CREATE VIEW v1 WITH SCHEMABINDING AS SELECT name FROM dbo.source;
    CREATE VIEW v2 AS SELECT name FROM v1 WITH (NOEXPAND);
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.paths == [["column[master.dbo.source.name]", "column[master.dbo.v1.name]", "column[master.dbo.v2.name]"]]
    assert len(h.edges) == 2


def test__view_indexed_schemabound(holder):
    sql = """
    CREATE TABLE source (id INT, name VARCHAR(50));

    CREATE VIEW v WITH SCHEMABINDING AS
    SELECT id, name FROM dbo.source;
    CREATE UNIQUE CLUSTERED INDEX ix_v_id ON v (id);
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert ["column[master.dbo.source.name]", "column[master.dbo.v.name]"] in h.paths
    assert ["column[master.dbo.source.id]", "column[master.dbo.v.id]"] in h.paths
    assert len(h.edges) == 2
