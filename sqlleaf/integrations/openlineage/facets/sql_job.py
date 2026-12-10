from __future__ import annotations

import typing as t
from dataclasses import dataclass

from sqlleaf.integrations.openlineage.facets.constants import PRODUCER, SQL_JOB_SCHEMA_URL
from sqlleaf.lineage import Lineage


@dataclass(frozen=True)
class SQLJobFacet:
    FACET_KEY: t.ClassVar[str] = "sql"

    producer: str
    query: str
    dialect: str
    schema_url: str = SQL_JOB_SCHEMA_URL

    def to_dict(self) -> dict:
        return {"_producer": self.producer, "_schemaURL": self.schema_url, "query": self.query, "dialect": self.dialect}

    def to_facet(self) -> dict[str, dict]:
        return {self.FACET_KEY: self.to_dict()}


def sql_job_facet(lin: Lineage, producer: str = PRODUCER) -> SQLJobFacet | None:
    """
    Convert the current (most recent) query into OpenLineage's SQL job facet, excluding any setup statements before it.
    """
    queries = lin.get_original_queries()
    if not queries:
        return None

    current = queries[-1]
    dialect = current.dialect
    return SQLJobFacet(producer=producer, query=current.statement.sql(dialect=dialect), dialect=dialect)
