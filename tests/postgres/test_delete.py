import os
import sys

from tests.new_fixtures import holder as holder

sys.path.append(os.path.join(os.path.dirname(__file__), "..", "..", ".."))

DIALECT = "postgres"


def test__delete_using_values(holder):
    sql = """
    CREATE TABLE target (id INT);
    DELETE FROM target AS t
    USING (VALUES (1)) AS v(id)
    WHERE t.id = v.id;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.holders[-1].transformed.statement.sql(dialect=DIALECT) == (
        "DELETE FROM public.target AS t USING (SELECT 1 AS id) AS v(id)"
    )
    assert h.paths == []
