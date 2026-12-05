import logging

from sqlglot import exp

from sqlleaf import util
from sqlleaf.dialects.plpgsql import pgexp
from sqlleaf.models.query import (
    Query,
)
from sqlleaf.processors.transformer.query.base import BaseQueryTransformer

logger = logging.getLogger("sqlleaf")


def transform_statement(query: Query) -> exp.Expr:
    """
    Transform the statement of an SQL query into a single, normalized form that we can easily generate lineage from.

    This runs a series of transformations specific to each query type. Queries register their own
    transformation functions to ensure that the statement is fully qualified, with all columns added and
    functions substituted so that they can be extracted into a graph by the generator.

    The caller (the Collector) is responsible for building a Query from the returned statement.
    """
    initial_statement = util.copy_expression(query.statement)

    # TODO: figure out a proper way to select the statement to transform
    transformed_statement = _transform_statement(statement=initial_statement, query=query)

    if isinstance(initial_statement, pgexp.PGOpen):
        return initial_statement

    return transformed_statement


def _transform_statement(statement: exp.Expr, query: Query) -> exp.Expr:
    """
    Perform a series of transformations against an SQL statement.
    Dispatches to the appropriate transformer class based on the query type.
    """
    logger.debug("---- Transformer ---")
    logger.debug(f"Query: {statement.sql(dialect=query.dialect)}")

    transformer = BaseQueryTransformer.from_query(query)

    logger.debug(f"Transforming: {type(query).__name__} - {statement.__class__} using {type(transformer).__name__}")

    stmt = transformer.preprocess(statement)
    logger.debug(f"After pre-process: {type(stmt)} - {stmt.sql(dialect=query.dialect)}")
    stmt = transformer.transform(stmt)
    logger.debug(f"After process: {type(stmt)} - {stmt.sql(dialect=query.dialect)}")
    stmt = transformer.postprocess(stmt)
    logger.debug(f"After post-process: {type(stmt)} - {stmt.sql(dialect=query.dialect)}")
    logger.debug("---- Transformer End ---")
    return stmt
