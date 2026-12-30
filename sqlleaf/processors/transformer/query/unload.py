"""
UnloadTransformer — handles UNLOAD statement transformations.
"""

from sqlglot import exp

from sqlleaf.util.log import transformation
from sqlleaf.models.query import UnloadQuery
from sqlleaf.processors.transformer.query.base import BaseQueryTransformer


class UnloadTransformer(BaseQueryTransformer[exp.Command]):
    """Transformer for UNLOAD statements."""
    QUERY = UnloadQuery

    @transformation
    def transform(self, statement: exp.Command) -> exp.Command:
        return statement
