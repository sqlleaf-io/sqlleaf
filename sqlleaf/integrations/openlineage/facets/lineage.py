from __future__ import annotations

import typing as t
from dataclasses import dataclass
from dataclasses import field as dataclass_field
from enum import StrEnum

from sqlleaf.core import Lineage
from sqlleaf.integrations.openlineage.facets.constants import LINEAGE_SCHEMA_URL, PRODUCER
from sqlleaf.models.node import ColumnNode, EdgeAttributes, NodeAttributes
from sqlleaf.models.node.edges import EdgeState, EdgeSubtype
from sqlleaf.path import LineagePath

"""
LineageDatasetFacet has superseded ColumnLineageDatasetFacet.
"""


class TransformationType(StrEnum):
    DIRECT = "DIRECT"  # The input is part of the output value
    INDIRECT = "INDIRECT"  # The input affects the output value but isn't part of it


class TransformationSubType(StrEnum):
    # DIRECT
    IDENTITY = "IDENTITY"  # The value is copied as is
    TRANSFORMATION = "TRANSFORMATION"  # The value is changed row by row, e.g. by a function or expression
    AGGREGATION = "AGGREGATION"  # The value is aggregated over multiple input rows

    # INDIRECT
    JOIN = "JOIN"  # The input is used in a join condition
    FILTER = "FILTER"  # The input is used in WHERE or HAVING
    GROUP_BY = "GROUP_BY"  # The output is aggregated based on the input
    SORT = "SORT"  # The output is ordered by the input
    WINDOW = "WINDOW"  # The input is used in PARTITION BY or ORDER BY of a window
    CONDITIONAL = "CONDITIONAL"  # The input is used in IF, CASE WHEN or COALESCE


DirectSubtype = t.Literal[
    TransformationSubType.IDENTITY,
    TransformationSubType.TRANSFORMATION,
    TransformationSubType.AGGREGATION,
]

IndirectSubtype = t.Literal[
    TransformationSubType.JOIN,
    TransformationSubType.FILTER,
    TransformationSubType.GROUP_BY,
    TransformationSubType.SORT,
    TransformationSubType.WINDOW,
    TransformationSubType.CONDITIONAL,
]


# Maps sqlleaf edge subtypes to OL's DIRECT subtypes. OL has fewer subtypes, so anything that shapes the output
# without being copied or aggregated (functions, literals, control arguments, unknown) is a TRANSFORMATION.
_SQLLEAF_TO_OPENLINEAGE_SUBTYPES: dict[EdgeSubtype | None, DirectSubtype] = {
    EdgeSubtype.IDENTITY: TransformationSubType.IDENTITY,
    EdgeSubtype.TRANSFORM: TransformationSubType.TRANSFORMATION,
    EdgeSubtype.AGGREGATE: TransformationSubType.AGGREGATION,
    EdgeSubtype.CONTROL: TransformationSubType.TRANSFORMATION,
    EdgeSubtype.UNKNOWN: TransformationSubType.TRANSFORMATION,
    None: TransformationSubType.TRANSFORMATION,
}


def combine_subtypes(hops: list[EdgeAttributes]) -> DirectSubtype:
    """
    Combine the mapped subtypes of chained DIRECT hops: an aggregation anywhere makes the path an aggregation,
    otherwise any transformation makes it a transformation. Only a path made entirely of copies is an identity.
    """
    subtypes = {_SQLLEAF_TO_OPENLINEAGE_SUBTYPES[hop.subtype] for hop in hops}
    if TransformationSubType.AGGREGATION in subtypes:
        return TransformationSubType.AGGREGATION
    if subtypes == {TransformationSubType.IDENTITY}:
        return TransformationSubType.IDENTITY
    return TransformationSubType.TRANSFORMATION


@dataclass(frozen=True)
class LineageTransformation:
    """Describes how an input field contributes to an output field. Only DIRECT edges are produced for now."""

    subtype: DirectSubtype | IndirectSubtype
    description: str = ""
    masking: bool = False
    type: t.Literal[TransformationType.DIRECT, TransformationType.INDIRECT] = TransformationType.DIRECT

    def to_dict(self) -> dict:
        return {
            "type": self.type,
            "subtype": self.subtype,
            "description": self.description,
            "masking": self.masking,
        }


@dataclass(frozen=True)
class LineageFieldEntry:
    """The lineage of a single output field, keyed by its name in `LineageDatasetFacet.fields`."""

    inputs: list[LineageDatasetInput] = dataclass_field(default_factory=list)


@dataclass(frozen=True)
class LineageDatasetInput:
    namespace: str
    name: str
    field: str | None = None
    transformations: list[LineageTransformation] = dataclass_field(default_factory=list)

    def to_dict(self) -> dict:
        result = {
            "type": "DATASET",
            "namespace": self.namespace,
            "name": self.name,
            "transformations": [transformation.to_dict() for transformation in self.transformations],
        }
        if self.field is not None:
            result["field"] = self.field
        return result


_FieldInputs = dict[tuple[str, str], list[LineageTransformation]]


def _lineage_inputs(inputs: _FieldInputs, namespace: str) -> list[LineageDatasetInput]:
    return [
        LineageDatasetInput(namespace=namespace, name=name, field=field, transformations=transformations)
        for (name, field), transformations in inputs.items()
    ]


def _fields(columns: dict[str, _FieldInputs], namespace: str) -> dict[str, LineageFieldEntry]:
    return {column: LineageFieldEntry(inputs=_lineage_inputs(inputs, namespace)) for column, inputs in columns.items()}


def _lineage_body(inputs: list[LineageDatasetInput], fields: dict[str, LineageFieldEntry]) -> dict:
    return {
        "inputs": [input_field.to_dict() for input_field in inputs],
        "fields": {
            column: {"inputs": [input_field.to_dict() for input_field in field.inputs]}
            for column, field in fields.items()
        },
    }


def _dataset_inputs(columns: dict[str, _FieldInputs], namespace: str) -> list[LineageDatasetInput]:
    """
    The source datasets feeding the target, as dataset-wide inputs without a field or transformations.
    """
    names = dict.fromkeys(name for inputs in columns.values() for name, _ in inputs)
    return [LineageDatasetInput(namespace=namespace, name=name) for name in names]


@dataclass(frozen=True)
class LineageDatasetFacet:
    producer: str
    inputs: list[LineageDatasetInput] = dataclass_field(default_factory=list)
    fields: dict[str, LineageFieldEntry] = dataclass_field(default_factory=dict)
    schema_url: str = LINEAGE_SCHEMA_URL

    def to_dict(self) -> dict:
        return {"_producer": self.producer, "_schemaURL": self.schema_url, **_lineage_body(self.inputs, self.fields)}


@dataclass(frozen=True)
class LineageDatasetEntry:
    namespace: str
    name: str
    inputs: list[LineageDatasetInput] = dataclass_field(default_factory=list)
    fields: dict[str, LineageFieldEntry] = dataclass_field(default_factory=dict)

    def to_dict(self) -> dict:
        return {
            "type": "DATASET",
            "namespace": self.namespace,
            "name": self.name,
            **_lineage_body(self.inputs, self.fields),
        }


@dataclass(frozen=True)
class LineageJobFacet:
    """The lineage of a job, with one entry per target dataset."""

    producer: str
    entries: list[LineageDatasetEntry] = dataclass_field(default_factory=list)
    schema_url: str = LINEAGE_SCHEMA_URL

    def to_dict(self) -> dict:
        return {
            "_producer": self.producer,
            "_schemaURL": self.schema_url,
            "entries": [entry.to_dict() for entry in self.entries],
        }


def lineage_dataset_facets(lin: Lineage, namespace: str, producer: str = PRODUCER) -> dict[str, LineageDatasetFacet]:
    """
    Convert the lineage into OpenLineage's lineage dataset facet, keyed by the output dataset name.
    """
    return {
        dataset: LineageDatasetFacet(
            producer=producer, inputs=_dataset_inputs(columns, namespace), fields=_fields(columns, namespace)
        )
        for dataset, columns in _group_column_lineage(lin.get_paths()).items()
    }


def lineage_job_facet(lin: Lineage, namespace: str, producer: str = PRODUCER) -> LineageJobFacet:
    """
    Convert the lineage into OpenLineage's lineage job facet, with one entry per output dataset.
    """
    return LineageJobFacet(
        producer=producer,
        entries=[
            LineageDatasetEntry(
                namespace=namespace,
                name=dataset,
                inputs=_dataset_inputs(columns, namespace),
                fields=_fields(columns, namespace),
            )
            for dataset, columns in _group_column_lineage(lin.get_paths()).items()
        ],
    )


def _is_table_column(node: NodeAttributes) -> bool:
    """
    Only include actual objects, not derived ones.
    """
    return isinstance(node, ColumnNode) and node.is_object()


def _table_name(node: ColumnNode) -> str:
    return ".".join(part for part in (node.catalog, node.schema, node.table) if part)


_GroupedLineage = dict[str, dict[str, _FieldInputs]]


def _group_column_lineage(paths: t.Iterable[LineagePath]) -> _GroupedLineage:
    """
    Group the paths by output dataset and field, mapping each to its source fields and their transformations.

    Each path is split at the physical table columns it passes through, so CTEs, derived tables and functions
    are never exposed as datasets or fields.
    """
    facets: _GroupedLineage = {}

    for p in paths:
        nodes = p.node_hops()
        table_columns = [i for i, node in enumerate(nodes) if _is_table_column(node)]

        for start, end in zip(table_columns, table_columns[1:]):
            hops = p.hops[start:end]
            if any(hop.state in [EdgeState.DELETED, EdgeState.INACTIVE] for hop in hops):
                # Skip non-ACTIVE edges
                continue

            source = t.cast(ColumnNode, nodes[start])
            target = t.cast(ColumnNode, nodes[end])
            transformation = LineageTransformation(subtype=combine_subtypes(hops))

            fields = facets.setdefault(_table_name(target), {}).setdefault(target.name, {})
            transformations = fields.setdefault((_table_name(source), source.name), [])
            if transformation not in transformations:
                transformations.append(transformation)

    return facets
