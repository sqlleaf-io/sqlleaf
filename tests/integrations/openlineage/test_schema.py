
import sqlleaf
from sqlleaf.integrations import openlineage
from sqlleaf.integrations.openlineage import PRODUCER, SCHEMA_DATASET_SCHEMA_URL
from tests.integrations.openlineage.helpers import NAMESPACE, _lineage


def test__schema_dataset_facets__empty_graph():
    lineage = sqlleaf.Lineage()

    assert openlineage.schema_dataset_facets(lineage, namespace=NAMESPACE, producer=PRODUCER) == {}


def test__schema_dataset_facets__fields_from_table_definitions():
    lineage = _lineage("""
    INSERT INTO fruit.processed (name) SELECT name FROM fruit.raw;
    """)

    facets = openlineage.schema_dataset_facets(lineage, namespace=NAMESPACE, producer=PRODUCER)

    assert list(facets.keys()) == ["fruit.raw", "fruit.processed"]
    assert facets["fruit.raw"].namespace == NAMESPACE
    assert facets["fruit.raw"].to_dict() == {
        "_producer": PRODUCER,
        "_schemaURL": SCHEMA_DATASET_SCHEMA_URL,
        "fields": [
            {"name": "name", "type": "TEXT", "ordinal_position": 1},
            {"name": "price", "type": "INT", "ordinal_position": 2},
        ],
    }
    assert facets["fruit.raw"].to_facet() == {"schema": facets["fruit.raw"].to_dict()}


def test__schema_dataset_facets__ctas_target_included():
    lineage = _lineage("""
    CREATE TABLE fruit.doubled AS SELECT name, price * 2 AS doubled FROM fruit.raw;
    """)

    facets = openlineage.schema_dataset_facets(lineage, namespace=NAMESPACE, producer=PRODUCER)

    assert list(facets.keys()) == ["fruit.raw", "fruit.processed", "fruit.doubled"]
    assert [(field.name, field.ordinal_position) for field in facets["fruit.doubled"].fields] == [
        ("name", 1),
        ("doubled", 2),
    ]


def test__schema_dataset_facets__keys_match_lineage_dataset_names():
    lineage = _lineage("""
    INSERT INTO FRUIT.processed (name) SELECT Name FROM fruit.RAW;
    """)

    schema = openlineage.schema_dataset_facets(lineage, namespace=NAMESPACE, producer=PRODUCER)
    lineage_facets = openlineage.lineage_dataset_facets(lineage, namespace=NAMESPACE)

    assert list(lineage_facets.keys()) == ["fruit.processed"]
    assert set(lineage_facets.keys()) <= set(schema.keys())
