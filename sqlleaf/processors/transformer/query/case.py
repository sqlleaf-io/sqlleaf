from sqlglot import exp

from sqlleaf.util.log import transformation
from sqlleaf.dialects.plpgsql import pgexp
from sqlleaf.models.query import CaseQuery
from sqlleaf.processors.transformer.query.base import BaseQueryTransformer


class CaseTransformer(BaseQueryTransformer[pgexp.PGCase]):
    QUERY = CaseQuery

    @transformation
    def transform(self, statement: pgexp.PGCase) -> pgexp.PGCase:
        return statement
