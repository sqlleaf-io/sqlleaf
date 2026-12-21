"""
DeleteTransformer — handles DELETE statement transformations.
"""

from sqlglot import exp

from sqlleaf.util.log import transformation
from sqlleaf.models.query import DeleteQuery
from sqlleaf.processors.transformer.query.base import BaseQueryTransformer


class DeleteTransformer(BaseQueryTransformer):
    """Transformer for DELETE statements."""
    QUERY = DeleteQuery

    @transformation
    def transform(self, statement: exp.Delete) -> exp.Delete:
        self._transform_inner_ctes(statement)
        return statement
