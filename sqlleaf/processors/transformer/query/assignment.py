import logging

from sqlglot import exp

from sqlleaf.util.log import transformation
from sqlleaf.models.query import AssignmentQuery
from sqlleaf.processors.transformer.query.base import BaseQueryTransformer

logger = logging.getLogger("sqlleaf")


class AssignmentTransformer(BaseQueryTransformer):
    QUERY = AssignmentQuery

    @transformation
    def postprocess(self, statement: exp.Expr) -> exp.Expr:
        if qry := statement.args.get("query"):
            super().postprocess(qry)
            # TODO: the transformer functions need to be stateless to prevent this weirdness
            return statement
        return super().postprocess(statement)
