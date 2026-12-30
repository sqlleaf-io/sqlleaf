"""
MultitableInsertTransformer — handles MultitableInserts statement transformations.
"""

from sqlglot import exp

from sqlleaf.util.log import transformation
from sqlleaf.models.query import MultitableInsertQuery
from sqlleaf.processors.transformer.query.base import BaseQueryTransformer


class MultitableInsertTransformer(BaseQueryTransformer[exp.MultitableInserts]):
    """Transformer for MultitableInserts statements."""
    QUERY = MultitableInsertQuery

    @transformation
    def transform(self, statement: exp.MultitableInserts) -> exp.MultitableInserts:
        return statement
