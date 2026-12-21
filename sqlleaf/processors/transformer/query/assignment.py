import logging

from sqlleaf.util.log import transformation
from sqlleaf.models.query import AssignmentQuery
from sqlleaf.processors.transformer.query.base import BaseQueryTransformer
from sqlleaf.typing import E

logger = logging.getLogger("sqlleaf")


class AssignmentTransformer(BaseQueryTransformer):
    QUERY = AssignmentQuery

    @transformation
    def postprocess(self, statement: E) -> E:
        if qry := statement.args.get("query"):
            super().postprocess(qry)
            # TODO: the transformer functions need to be stateless to prevent this weirdness
            return statement
        return super().postprocess(statement)
