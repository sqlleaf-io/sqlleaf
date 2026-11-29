import os
import sys

import pytest
import sqlglot

from tests.new_fixtures import holder as holder

sys.path.append(os.path.join(os.path.dirname(__file__), "..", "..", ".."))

DIALECT = "tsql"


def test__bulk_insert_fails(holder):
    with pytest.raises(sqlglot.errors.ParseError) as e:
        sql = """
        CREATE TABLE t2 (id INT, val VARCHAR(50));
        BULK INSERT t2 FROM 'C:\\data\\t2.csv' WITH (FIELDTERMINATOR = ',', ROWTERMINATOR = '\\n', FIRSTROW = 2);
        """
        h = holder(sql=sql, dialect=DIALECT)
        assert h.paths == []
    assert e.value.args[0].startswith("Invalid expression / Unexpected token.")
