import logging

from sqlglot import exp

from sqlleaf.util.log import transformation
from sqlleaf.models.query import PrepareQuery
from sqlleaf.processors.transformer.query.base import BaseQueryTransformer

logger = logging.getLogger("sqlleaf")


class PrepareTransformer(BaseQueryTransformer[exp.Command]):
    QUERY = PrepareQuery

    @transformation
    def preprocess(self, statement: exp.Command) -> exp.Command:
        """
        Override the preprocess() function because we need to select and transform OPEN's cursor expression.
        We do the transformation here, which just lifts the referenced cursor query, transforms it, and assigns
        it back to the OPEN statement.
        """
        return super().preprocess(statement)
