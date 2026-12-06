import os
import sys

import pytest

from sqlleaf import exception
from tests.new_fixtures import holder as holder

sys.path.append(os.path.join(os.path.dirname(__file__), "..", "..", ".."))

DIALECT = "clickhouse"


def test__dialect_unregistered_still_succeeds(holder):
    sql = """
    CREATE TABLE t1 (id INT, val INT, name VARCHAR(10));
    CREATE TABLE t2 (id INT, val INT, name VARCHAR(10));
    INSERT INTO t1 (id, val, name) SELECT id, val, name FROM t2;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.holders[2].original.statement.sql(dialect=DIALECT) == (
        "INSERT INTO t1 (id, val, name) SELECT id, val, name FROM t2"
    )
    assert h.paths == [
        ["column[t2.id]", "column[t1.id]"],
        ["column[t2.val]", "column[t1.val]"],
        ["column[t2.name]", "column[t1.name]"],
    ]


def test__dialect_empty_fails(holder):
    with pytest.raises(exception.SqlLeafException, match="An empty dialect cannot be provided."):
        sql = """
        SELECT 1;
        """
        holder(sql=sql, dialect="")
