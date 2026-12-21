from sqlleaf.util.log import transformation
from sqlleaf.models.query import CaseQuery
from sqlleaf.processors.transformer.query.base import BaseQueryTransformer
from sqlleaf.typing import E


class CaseTransformer(BaseQueryTransformer):
    QUERY = CaseQuery

    @transformation
    def transform(self, statement: E) -> E:
        return statement
