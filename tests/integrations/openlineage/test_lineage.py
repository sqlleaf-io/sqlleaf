import sqlleaf
from sqlleaf.integrations import openlineage
from sqlleaf.integrations.openlineage import LINEAGE_SCHEMA_URL, PRODUCER
from sqlleaf.integrations.openlineage.facets.lineage import LineageDatasetInput
from tests.integrations.openlineage.helpers import NAMESPACE, _lineage, _summarise, _to_openlineage


def test__lineage_dataset_facets__empty_graph():
    assert openlineage.lineage_dataset_facets(sqlleaf.Lineage(), namespace=NAMESPACE) == {}


def test__lineage_dataset_facets__identity():
    facets = _to_openlineage("""
    INSERT INTO fruit.processed (name) SELECT name FROM fruit.raw;
    """)

    assert _summarise(facets) == {
        "fruit.processed": {
            "name": [("fruit.raw", "name", "IDENTITY")],
        },
    }
    facet = facets["fruit.processed"]
    assert facet.producer == PRODUCER
    assert facet.schema_url == LINEAGE_SCHEMA_URL
    assert facet.fields["name"].inputs[0].namespace == NAMESPACE


def test__lineage_dataset_facets__transformation_and_aggregation():
    facets = _to_openlineage("""
    INSERT INTO fruit.processed (name, total)
    SELECT UPPER(name), SUM(price) FROM fruit.raw GROUP BY UPPER(name);
    """)

    assert _summarise(facets) == {
        "fruit.processed": {
            "name": [("fruit.raw", "name", "TRANSFORMATION")],
            "total": [("fruit.raw", "price", "AGGREGATION")],
        },
    }


def test__lineage_dataset_facets__ctes_are_not_datasets():
    facets = _to_openlineage("""
    INSERT INTO fruit.processed (name)
    WITH c AS (SELECT name AS n FROM fruit.raw)
    SELECT n FROM c;
    """)

    assert list(facets.keys()) == ["fruit.processed"]
    assert _summarise(facets) == {
        "fruit.processed": {
            "name": [("fruit.raw", "name", "IDENTITY")],
        },
    }


def test__lineage_dataset_facets__cte_transformation_is_combined():
    facets = _to_openlineage("""
    INSERT INTO fruit.processed (name)
    WITH c AS (SELECT UPPER(name) AS n FROM fruit.raw)
    SELECT n FROM c;
    """)

    assert _summarise(facets) == {
        "fruit.processed": {
            "name": [("fruit.raw", "name", "TRANSFORMATION")],
        },
    }


def test__lineage_dataset_facets__indirect_edges_are_excluded():
    facets = _to_openlineage("""
    INSERT INTO fruit.processed (name) SELECT name FROM fruit.raw WHERE price > 1;
    """)

    assert _summarise(facets) == {
        "fruit.processed": {
            "name": [("fruit.raw", "name", "IDENTITY")],
        },
    }


def test__lineage_dataset_facets__dict_shape():
    lineage = _lineage("""
    INSERT INTO fruit.processed (name) SELECT UPPER(name) FROM fruit.raw;
    """)

    facet = openlineage.lineage_dataset_facets(lineage, namespace=NAMESPACE, producer=PRODUCER)["fruit.processed"]

    assert facet.to_dict() == {
        "_producer": PRODUCER,
        "_schemaURL": LINEAGE_SCHEMA_URL,
        "inputs": [{"type": "DATASET", "namespace": NAMESPACE, "name": "fruit.raw", "transformations": []}],
        "fields": {
            "name": {
                "inputs": [
                    {
                        "type": "DATASET",
                        "namespace": NAMESPACE,
                        "name": "fruit.raw",
                        "field": "name",
                        "transformations": [
                            {"type": "DIRECT", "subtype": "TRANSFORMATION", "description": "", "masking": False},
                        ],
                    },
                ],
            },
        },
    }


def test__lineage_dataset_facets__inputs_exclude_ctes():
    lineage = _lineage("""
    INSERT INTO fruit.processed (name)
    WITH c AS (SELECT name AS n FROM fruit.raw)
    SELECT n FROM c;
    """)

    facet = openlineage.lineage_dataset_facets(lineage, namespace=NAMESPACE, producer=PRODUCER)["fruit.processed"]

    assert facet.inputs == [LineageDatasetInput(namespace=NAMESPACE, name="fruit.raw")]


def test__lineage_job_facet__empty_graph():
    lineage = sqlleaf.Lineage()

    assert openlineage.lineage_job_facet(lineage, namespace=NAMESPACE, producer=PRODUCER).to_dict()["entries"] == []


def test__lineage_job_facet__entries_per_target_dataset():
    lineage = _lineage("""
    INSERT INTO fruit.processed (name) SELECT name FROM fruit.raw;
    """)

    facet = openlineage.lineage_job_facet(lineage, namespace=NAMESPACE, producer=PRODUCER)

    assert facet.to_dict() == {
        "_producer": PRODUCER,
        "_schemaURL": LINEAGE_SCHEMA_URL,
        "entries": [
            {
                "type": "DATASET",
                "namespace": NAMESPACE,
                "name": "fruit.processed",
                "inputs": [{"type": "DATASET", "namespace": NAMESPACE, "name": "fruit.raw", "transformations": []}],
                "fields": {
                    "name": {
                        "inputs": [
                            {
                                "type": "DATASET",
                                "namespace": NAMESPACE,
                                "name": "fruit.raw",
                                "field": "name",
                                "transformations": [
                                    {"type": "DIRECT", "subtype": "IDENTITY", "description": "", "masking": False},
                                ],
                            },
                        ],
                    },
                },
            },
        ],
    }
