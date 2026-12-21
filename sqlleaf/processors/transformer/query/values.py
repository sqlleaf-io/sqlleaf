from sqlglot import exp

from sqlleaf.util.log import transformation
from sqlleaf.models.query import ValuesQuery
from sqlleaf.processors.transformer.query.base import BaseQueryTransformer


class ValuesTransformer(BaseQueryTransformer):
    QUERY = ValuesQuery

    @transformation
    def transform(self, statement: exp.Values) -> exp.Values:
        return statement
