"""
CTASTransformer — handles CREATE TABLE AS SELECT (CTAS) statement transformations.
"""

from sqlglot import exp

from sqlleaf.util.log import transformation
from sqlleaf.models.query import CTASQuery
from sqlleaf.processors.qualifier import expander
from sqlleaf.processors.substitutor import substitute
from sqlleaf.processors.transformer.query.base import BaseQueryTransformer
from sqlleaf.processors.typing.type_annotator import annotate_statement


class CTASTransformer(BaseQueryTransformer):
    """Transformer for CTAS (CREATE TABLE AS) statements."""
    QUERY = CTASQuery

    @transformation
    def preprocess(self, statement: exp.Create) -> exp.Create:
        if exec_prop := statement.find(exp.ExecuteAsProperty):
            statement = self._substitute_execute(statement, exec_prop)
        return super().preprocess(statement)

    @transformation
    def transform(self, statement: exp.Create) -> exp.Create:
        # Note: VALUES->SELECT conversion is already performed by preprocess() (via
        # BaseQueryTransformer.normalize_all_values); statement.expression is already
        # clean of any exp.Values nodes.
        if statement.expression:
            self._convert_substituted_table_to_select(statement)
        return statement

    @transformation
    def postprocess(self, statement: exp.Create) -> exp.Create:
        statement = super().postprocess(statement)
        expander.rename_selects_to_target_columns(statement, self.query.dialect, self.query.object_mapping)
        annotate_statement(statement, self.query.object_mapping)
        return statement

    @transformation
    def _substitute_execute(self, statement: exp.Create, exec_prop: exp.ExecuteAsProperty) -> exp.Create:
        """
        Replace 'EXECUTE <plan>' in 'CREATE TABLE AS' with the statement of the plan.

        Example:
            PREPARE stmt AS SELECT 1 AS one;
            CREATE TABLE t AS EXECUTE stmt;
            ->
            CREATE TABLE t AS SELECT 1 AS one;
        """
        if isinstance(exec_prop.this, exp.Anonymous):
            execute_name = exec_prop.this.this
            execute_args = exec_prop.this.expressions
        else:
            execute_name = exec_prop.this.name
            execute_args = []

        result_expr = substitute.resolve_execute_statement(execute_name, execute_args, self.query.object_mapping)

        statement.set("expression", result_expr)
        exec_prop.pop()
        return statement

    @transformation
    def _convert_substituted_table_to_select(self, statement: exp.Create) -> None:
        """
        Convert "CREATE TABLE w AS TABLE x" to "CREATE TABLE w AS SELECT * FROM x".

        The former statement is not actually valid SQL; it only appears after the substitution functions have
        run over an EXECUTE, i.e.:
            PREPARE stmt AS TABLE x;
            CREATE TABLE w AS EXECUTE stmt;
            ->
            CREATE TABLE w AS TABLE x;
            ->
            CREATE TABLE w AS SELECT * FROM x;
        This is handled separately from _convert_table_as_select(), which handles all other TABLE cases.
        """
        expr = statement.expression
        if self.query.dialect == "postgres" and isinstance(expr, exp.Alias):
            if expr.this.name.upper() == "TABLE":
                expr.replace(exp.select("*").from_(expr.alias))
