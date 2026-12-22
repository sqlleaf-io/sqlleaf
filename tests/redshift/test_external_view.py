import os
import sys

from tests.new_fixtures import holder as holder

sys.path.append(os.path.join(os.path.dirname(__file__), "..", "..", ".."))


DIALECT = "redshift"

"""
catalog_name.schema_name.view_name | awsdatacatalog.dbname.view_name | external_schema_name.view_name

The notation of the schema to use when creating the view. You can specify to use the AWS Glue Data Catalog, a Glue database that you created, or an external schema that you created. See CREATE DATABASE and CREATE EXTERNAL SCHEMA for more information.

"""
#
#
# def test__external_view(holder):
#     sql = """
#     CREATE EXTERNAL VIEW fruit.ext_view
#     AS SELECT name, age FROM fruit.raw;
#     """
#     h = holder(sql=sql, dialect=DIALECT, with_tables=True)
#
#     assert h.paths == [
#         ["column[fruit.raw.name]", "column[fruit.ext_view.name]"],
#         ["column[fruit.raw.age]", "column[fruit.ext_view.age]"],
#     ]
#     assert h.nodes_full == [
#         "column[name=age type=INT properties=[kind=view subkind=external table=ext_view schema=fruit]]",
#         "column[name=name type=VARCHAR properties=[kind=view subkind=external table=ext_view schema=fruit]]",
#         "column[name=age type=INT properties=[kind=table table=raw schema=fruit]]",
#         "column[name=name type=VARCHAR properties=[kind=table table=raw schema=fruit]]",
#     ]
#     assert len(h.nodes) == 4
#     assert len(h.edges) == 2
#
#
# def test__external_view_protected(holder):
#     sql = """
#     CREATE EXTERNAL PROTECTED VIEW fruit.ext_view
#     AS SELECT name, age FROM fruit.raw;
#     """
#     h = holder(sql=sql, dialect=DIALECT, with_tables=True)
#
#     assert h.paths == []
#     assert h.nodes_full == []
#     assert len(h.nodes) == 0
#     assert len(h.edges) == 0
#     assert len(h.collected_queries.unsupported) == 1
#
#
#
# def test__external_view_if_not_exists_before_name(holder):
#     sql = """
#     CREATE EXTERNAL VIEW IF NOT EXISTS fruit.ext_view
#     AS SELECT name, age FROM fruit.raw;
#     """
#     h = holder(sql=sql, dialect=DIALECT, with_tables=True)
#
#     assert h.paths == [
#         ["column[fruit.raw.name]", "column[fruit.ext_view.name]"],
#         ["column[fruit.raw.age]", "column[fruit.ext_view.age]"],
#     ]
#     assert len(h.nodes) == 4
#     assert len(h.edges) == 2
#
#
# # Unsupported: sqlglot only parses IF NOT EXISTS before the view name
# def test__external_view_if_not_exists_after_name(holder):
#     sql = """
#     CREATE EXTERNAL VIEW fruit.ext_view IF NOT EXISTS
#     AS SELECT name, age FROM fruit.raw;
#     """
#     h = holder(sql=sql, dialect=DIALECT, with_tables=True)
#
#     assert h.paths == []
#     assert h.nodes_full == []
#     assert len(h.edges) == 0
#     assert len(h.collected_queries.unsupported) == 1
#
#
# def test__external_view_without_schema(holder):
#     sql = """
#     CREATE EXTERNAL VIEW ext_view
#     AS SELECT name, age FROM fruit.raw;
#     """
#     h = holder(sql=sql, dialect=DIALECT, with_tables=True)
#
#     assert h.paths == [
#         ["column[fruit.raw.name]", "column[ext_view.name]"],
#         ["column[fruit.raw.age]", "column[ext_view.age]"],
#     ]
#     assert len(h.nodes) == 4
#     assert len(h.edges) == 2
#
#
# def test__external_view_catalog_schema_view(holder):
#     sql = """
#     CREATE EXTERNAL VIEW dev.fruit.ext_view
#     AS SELECT name, age FROM fruit.raw;
#     """
#     h = holder(sql=sql, dialect=DIALECT, with_tables=True)
#
#     assert h.paths == [
#         ["column[fruit.raw.name]", "column[dev.fruit.ext_view.name]"],
#         ["column[fruit.raw.age]", "column[dev.fruit.ext_view.age]"],
#     ]
#     assert len(h.nodes) == 4
#     assert len(h.edges) == 2
#
#
# def test__external_view_awsdatacatalog(holder):
#     sql = """
#     CREATE EXTERNAL VIEW awsdatacatalog.dbname.ext_view
#     AS SELECT name, age FROM fruit.raw;
#     """
#     h = holder(sql=sql, dialect=DIALECT, with_tables=True)
#
#     assert h.paths == [
#         ["column[fruit.raw.name]", "column[awsdatacatalog.dbname.ext_view.name]"],
#         ["column[fruit.raw.age]", "column[awsdatacatalog.dbname.ext_view.age]"],
#     ]
#     assert len(h.nodes) == 4
#     assert len(h.edges) == 2
#
#
# def test__external_view_external_schema_name(holder):
#     sql = """
#     CREATE EXTERNAL VIEW ext_schema.ext_view
#     AS SELECT name, age FROM fruit.raw;
#     """
#     h = holder(sql=sql, dialect=DIALECT, with_tables=True)
#
#     assert h.paths == [
#         ["column[fruit.raw.name]", "column[ext_schema.ext_view.name]"],
#         ["column[fruit.raw.age]", "column[ext_schema.ext_view.age]"],
#     ]
#     assert len(h.nodes) == 4
#     assert len(h.edges) == 2
