import sqlleaf
from sqlleaf.integrations import openlineage

DIALECT = "postgres"
NAMESPACE = "postgres"
TABLES = """
CREATE TABLE fruit.raw (name TEXT, price INT);
CREATE TABLE fruit.processed (name TEXT, total INT);
"""


def _lineage(sql: str) -> sqlleaf.Lineage:
    lineage = sqlleaf.Lineage()
    lineage.generate(sql=TABLES + sql, dialect=DIALECT, on_error="error")
    return lineage


def _to_openlineage(sql: str) -> dict:
    return openlineage.lineage_dataset_facets(_lineage(sql), namespace=NAMESPACE)


def _summarise(facets: dict) -> dict:
    """
    Flatten the facets into {dataset: {field: [(source dataset, source field, subtype), ...]}}
    """
    summary = {}
    for dataset, facet in facets.items():
        summary[dataset] = {}
        for column, field in facet.fields.items():
            summary[dataset][column] = [
                (input_field.name, input_field.field, transformation.subtype)
                for input_field in field.inputs
                for transformation in input_field.transformations
            ]
    return summary
