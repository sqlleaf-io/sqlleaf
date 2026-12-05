import logging

from sqlglot import exp

from sqlleaf.models.query import ExecuteQuery
from sqlleaf.processors.transformer.query.base import BaseQueryTransformer

logger = logging.getLogger("sqlleaf")


class ExecuteTransformer(BaseQueryTransformer):
    """
    Transformer for 'EXECUTE <plan>' statements.

    The EXECUTE is replaced by the statement of its PREPARE. That statement is transformed afterwards,
    exactly as it would have been had it been written in place of the EXECUTE.

    Example:
        PREPARE stmt AS INSERT INTO target SELECT name FROM source;
        EXECUTE stmt;
        ->
        INSERT INTO target SELECT name FROM source;
    """

    QUERY = ExecuteQuery

    def preprocess(self, statement: exp.Expr) -> exp.Expr:
        return self.transform_execute_into_plans_statement(
            execute_name=self.query.parameters.name,
            execute_arguments=self.query.parameters.arguments,
        )

    def postprocess(self, statement: exp.Expr) -> exp.Expr:
        # The statement of the plan is processed in full once it is the statement of its own query
        # TODO: add better explanation
        return statement
