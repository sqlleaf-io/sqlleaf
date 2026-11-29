import os
import sys

from tests.new_fixtures import holder as holder

sys.path.append(os.path.join(os.path.dirname(__file__), "..", "..", ".."))

from sqlleaf.models.query import SelectIntoQuery, SelectQuery, TableQuery

DIALECT = "postgres"


def test__select_into_table(holder):
    sql = """
    CREATE TABLE fruit.copied (name VARCHAR, kind VARCHAR);
    SELECT name, kind INTO fruit.copied FROM fruit.raw;
    """
    h = holder(sql=sql, dialect=DIALECT, with_tables=True)

    assert h.query_types == [TableQuery, SelectIntoQuery]
    assert h.paths == [
        ["column[fruit.raw.name]", "column[fruit.copied.name]"],
        ["column[fruit.raw.kind]", "column[fruit.copied.kind]"],
    ]
