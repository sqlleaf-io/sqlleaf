from sqlglot import exp

from sqlleaf.util.log import transformation
from sqlleaf.models.query import CaseQuery
from sqlleaf.processors.transformer.query.base import BaseQueryTransformer


class CaseTransformer(BaseQueryTransformer):
    QUERY = CaseQuery

    @transformation
    def transform(self, statement: exp.Expr) -> exp.Expr:
        return statement
