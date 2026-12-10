from __future__ import annotations

import typing as t
from dataclasses import dataclass
from dataclasses import field as dataclass_field

from sqlglot import exp

from sqlleaf.integrations.openlineage.facets.constants import PRODUCER, SCHEMA_DATASET_SCHEMA_URL
from sqlleaf.lineage import Lineage
from sqlleaf.models.query import CTASQuery, TableQuery


@dataclass(frozen=True)
class SchemaField:
    name: str
    type: str
    ordinal_position: int


@dataclass(frozen=True)
class SchemaDatasetFacet:
    """
    The schema of a dataset. `namespace` identifies the dataset alongside its name and is not part of the body.
    """

    FACET_KEY: t.ClassVar[str] = "schema"

    producer: str
    namespace: str
    fields: list[SchemaField] = dataclass_field(default_factory=list)
    schema_url: str = SCHEMA_DATASET_SCHEMA_URL

    def to_dict(self) -> dict:
        return {
            "_producer": self.producer,
            "_schemaURL": self.schema_url,
            "fields": [
                {"name": field.name, "type": field.type, "ordinal_position": field.ordinal_position}
                for field in self.fields
            ],
        }

    def to_facet(self) -> dict[str, dict]:
        return {self.FACET_KEY: self.to_dict()}


def schema_dataset_facets(lin: Lineage, namespace: str, producer: str = PRODUCER) -> dict[str, SchemaDatasetFacet]:
    """
    Convert the table and CTAS definitions into OpenLineage's schema dataset facet, keyed by the table name.
    """
    facets: dict[str, SchemaDatasetFacet] = {}
    for query in lin.get_original_queries():
        if not isinstance(query, (TableQuery, CTASQuery)):
            continue

        table = query.target_info.expression
        name = _table_name_from_expression(table)
        fields = [
            SchemaField(name=column.name, type=column.kind.sql(dialect=query.dialect), ordinal_position=position)
            for position, column in enumerate(query.get_column_defs(), start=1)
        ]
        facets[name] = SchemaDatasetFacet(producer=producer, namespace=namespace, fields=fields)
    return facets


def _table_name_from_expression(table: exp.Table) -> str:
    return ".".join(part for part in (table.catalog, table.db, table.name) if part)
