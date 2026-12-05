import logging

from sqlglot import exp

from sqlleaf.models.query import ExecuteDynamicQuery
from sqlleaf.processors.transformer.query.base import BaseQueryTransformer

logger = logging.getLogger("sqlleaf")


class ExecuteDynamicTransformer(BaseQueryTransformer):
    """
    Transformer for dynamic 'EXECUTE <command-string> [USING ...]' statements in PL/pgSQL.

    The EXECUTE is replaced by the statement parsed from its command string, with the USING arguments
    substituted for its positional parameters. That statement is transformed afterwards, exactly as it
    would have been had it been written in place of the EXECUTE.

    Example:
        DECLARE my_name varchar := 'there';
        EXECUTE 'INSERT INTO target (name) SELECT $1' USING my_name;
        ->
        INSERT INTO target (name) SELECT 'there'
    """

    QUERY = ExecuteDynamicQuery

    def preprocess(self, statement: exp.Expr) -> exp.Expr:
        resolved = self.resolve_dynamic_sql_command(
            command=self.query.command,
            using=self.query.using,
            object_mapping=self.query.object_mapping,
            dialect=self.query.dialect,
            error_statement=self.query.statement,
        )
        # The command could not be resolved; leave the EXECUTE as it is
        return resolved if resolved is not None else statement

    def postprocess(self, statement: exp.Expr) -> exp.Expr:
        # The statement of the command is processed in full once it is the statement of its own query
        return statement
