"""
MergeTransformer — handles MERGE statement transformations.
"""

from sqlglot import exp

from sqlleaf.util.log import transformation
from sqlleaf.models.query import MergeQuery
from sqlleaf.processors.transformer.query.base import BaseQueryTransformer


class MergeTransformer(BaseQueryTransformer[exp.Merge]):
    """Transformer for MERGE statements."""
    QUERY = MergeQuery

    @transformation
    def transform(self, statement: exp.Merge) -> exp.Merge:
        return statement
