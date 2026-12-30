import logging
import typing as t

from sqlglot import exp

from sqlleaf.util.log import transformation
from sqlleaf.dialects.plpgsql import pgexp
from sqlleaf.models.query import AssignmentQuery
from sqlleaf.processors.transformer.query.base import BaseQueryTransformer

logger = logging.getLogger("sqlleaf")


class AssignmentTransformer(BaseQueryTransformer[pgexp.PGDeclareItem | exp.PropertyEQ | exp.Declare]):
    QUERY = AssignmentQuery

    @transformation
    def postprocess(
        self, statement: pgexp.PGDeclareItem | exp.PropertyEQ | exp.Declare
    ) -> pgexp.PGDeclareItem | exp.PropertyEQ | exp.Declare:
        if qry := statement.args.get("query"):
            super().postprocess(t.cast(pgexp.PGDeclareItem | exp.PropertyEQ | exp.Declare, qry))
            # TODO: the transformer functions need to be stateless to prevent this weirdness
            return statement
        return super().postprocess(statement)
