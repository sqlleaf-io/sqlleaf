import sqlleaf
from sqlleaf.integrations import openlineage
from sqlleaf.integrations.openlineage import PRODUCER, SQL_JOB_SCHEMA_URL
from tests.integrations.openlineage.helpers import DIALECT, _lineage

# TODO: 'CALL()' and using UDFs. Test to see which queries are included


def test__sql_job_facet__current_query_only():
    lineage = _lineage("""
    INSERT INTO fruit.processed (name) SELECT name FROM fruit.raw;
    """)

    facet = openlineage.sql_job_facet(lineage, producer=PRODUCER)

    assert facet.to_facet() == {"sql": facet.to_dict()}
    assert facet.to_dict() == {
        "_producer": PRODUCER,
        "_schemaURL": SQL_JOB_SCHEMA_URL,
        "query": "INSERT INTO fruit.processed (name) SELECT name FROM fruit.raw",
        "dialect": DIALECT,
    }


def test__sql_job_facet__current_query_only_star():
    lineage = _lineage("""
    INSERT INTO fruit.processed (name, total) SELECT * FROM fruit.raw;
    """)

    facet = openlineage.sql_job_facet(lineage, producer=PRODUCER)

    assert facet.to_facet() == {"sql": facet.to_dict()}
    assert facet.to_dict() == {
        "_producer": PRODUCER,
        "_schemaURL": SQL_JOB_SCHEMA_URL,
        "query": "INSERT INTO fruit.processed (name, total) SELECT * FROM fruit.raw",
        "dialect": DIALECT,
    }


def test__sql_job_facet__empty_graph():
    lineage = sqlleaf.Lineage()

    assert openlineage.sql_job_facet(lineage, producer=PRODUCER) is None
