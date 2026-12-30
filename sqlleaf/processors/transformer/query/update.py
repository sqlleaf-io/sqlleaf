"""
UpdateTransformer — handles UPDATE (and MERGE → UPDATE, ON CONFLICT) statement transformations.
"""

import typing as t

from sqlglot import exp

from sqlleaf import exception
from sqlleaf.models.query import UpdateQuery
from sqlleaf.processors.transformer.expressions import normalize_values
from sqlleaf.processors.transformer.query.base import BaseQueryTransformer
from sqlleaf.util import column
from sqlleaf.util.log import transformation
from sqlleaf.util.scope import resolve_cte_target_table

EXCLUDED_PSEUDO_TABLE_NAME = "EXCLUDED"


class UpdateTransformer(BaseQueryTransformer[exp.Update | exp.Insert]):
    """Transformer for UPDATE statements."""

    QUERY = UpdateQuery

    @transformation
    def transform(self, statement: exp.Expr) -> exp.Update | exp.Insert:
        if isinstance(statement, exp.OnConflict):
            if isinstance(statement.parent, exp.Insert):
                self._replace_insert_defaults_with_values(statement.parent)
            statement = self._convert_on_conflict_to_update(statement)

        assert isinstance(statement, exp.Update)
        statement = self._add_information_from_merge(statement)
        self._replace_update_defaults_with_values(statement)
        self._rewrite_write_to_assignment(statement)
        statement = self._convert_update_to_insert(statement)

        return statement

    @transformation
    def _convert_on_conflict_to_update(self, statement: exp.OnConflict) -> exp.Update:
        """
        Convert the 'DO UPDATE' in:
            INSERT INTO <table> as t
            ON CONFLICT
            DO UPDATE SET name = EXCLUDED.name
        to:
            UPDATE <table> AS t
            SET name = name
        so that the expression has the correct columns/values.
        """
        parent = statement.parent
        assert isinstance(parent, exp.Insert)
        source = parent.expression
        target = self.query.get_target_as_table()

        insert_columns = self._extract_insert_columns(parent, target, include_system=False)
        insert_columns = insert_columns[: self._get_source_width(source) or len(insert_columns)]
        alias_name, alias_columns = self._resolve_excluded_alias(source, insert_columns)

        update_expr = exp.update(table=self.query.get_target_as_table())
        if parent_with := parent.args.get("with_"):
            update_expr.set("with_", parent_with.copy())

        update_expr = update_expr.from_(self._build_excluded_source(source, alias_name, alias_columns))

        for eq_expr in list(statement.expressions):
            right_expr = eq_expr.right

            if (
                self.query.dialect == "mysql"
                and isinstance(right_expr, exp.Anonymous)
                and right_expr.name.upper() == "VALUES"
            ):
                self._replace_values_with_excluded(right_expr, parent, insert_columns, alias_name, alias_columns)
            else:
                self._rewrite_excluded_references(right_expr, insert_columns, alias_name)

        update_expr.set("expressions", statement.expressions)
        normalize_values(self.query, update_expr)

        return update_expr

    def _resolve_excluded_alias(self, source: exp.Expr, insert_columns: list[str]) -> tuple[str, list[str]]:
        """
        Resolve the name and column names of the EXCLUDED row, honouring a MySQL row alias when present.

        Examples:
            `VALUES (1, 2) AS nw(i, n)` -> `('nw', ['i', 'n'])`;
            `SELECT 1, 2` -> `('excluded', insert_columns)`
        """
        alias_name = EXCLUDED_PSEUDO_TABLE_NAME.lower()
        alias_columns = insert_columns

        row_alias = source.args.get("alias") if isinstance(source, exp.Values) else None
        if row_alias:
            if row_alias.name:
                alias_name = row_alias.name
            if row_alias.columns:
                alias_columns = [c.name for c in row_alias.columns]

        return alias_name, alias_columns

    @transformation
    def _replace_values_with_excluded(
        self,
        call: exp.Anonymous,
        parent: exp.Insert,
        insert_columns: list[str],
        alias_name: str,
        alias_columns: list[str],
    ) -> None:
        """
        Replace a MySQL VALUES(col) call with a reference to the same column of the EXCLUDED row.

        Example:
            `VALUES(name)` -> `excluded.name`
        """
        values_col = call.expressions[0].name
        if values_col not in insert_columns:
            raise exception.MappingError(
                f"Column '{values_col}' does not exist in the expression list or the columns for table '{str(parent.this.this)}'"
            )

        column_name = alias_columns[insert_columns.index(values_col)]
        call.replace(exp.column(column_name, table=alias_name))

    @transformation
    def _rewrite_excluded_references(self, expr: exp.Expr, insert_columns: list[str], alias_name: str) -> None:
        """
        Rewrite the EXCLUDED.col references in an expression to the EXCLUDED row's alias, or to the column default when the INSERT did not supply the column.

        Example:
            `EXCLUDED.name` -> `excluded.name`
        """
        for col in list(expr.find_all(exp.Column)):
            is_excluded = (col.table or "").upper() == EXCLUDED_PSEUDO_TABLE_NAME

            if is_excluded and col.name in insert_columns:
                col.set("table", exp.to_identifier(alias_name))
            elif is_excluded:
                # The outer INSERT did not provide a value for this column, so Postgres uses its default
                col.replace(self._build_unsupplied_excluded_value(col.name))

    def _build_unsupplied_excluded_value(self, column_name: str) -> exp.Expr:
        """
        Build the value of an EXCLUDED column that the INSERT did not supply: the column's default or NULL.

        Example:
            `note text DEFAULT 'dflt'` -> `'dflt'`
        """
        table_query = self.query.object_mapping.lookup_table_query(table=self.query.get_target_as_table())
        col_def = next(c for c in table_query.get_column_defs() if c.name == column_name)
        return column.get_column_default_expression(col_def)

    def _get_source_width(self, source: exp.Query | exp.Values) -> int | None:
        """
        Get the number of columns an INSERT source produces, or None if a star makes it unknown.

        Example:
            `VALUES (1, 'a')` -> 2;
            `SELECT a FROM s UNION ALL SELECT b FROM s` -> 1;
            `SELECT * FROM s` -> None
        """
        if isinstance(source, exp.Values):
            return len(source.expressions[0].expressions)

        if any(select.is_star for select in source.selects):
            return None

        return len(source.selects)

    def _build_excluded_source(self, source: exp.Expr, alias_name: str, alias_columns: list[str]) -> exp.Subquery:
        """
        Wrap an INSERT source, unchanged, as a derived table named after the EXCLUDED pseudo-table.

        Example:
            `SELECT id FROM s UNION ALL SELECT id FROM r` -> `(SELECT id FROM s UNION ALL SELECT id FROM r) AS excluded(id)`
        """
        source = source.copy()
        if isinstance(source, exp.Values):
            source.set("alias", None)

        derived = source if isinstance(source, exp.Subquery) else exp.Subquery(this=source)
        derived.set(
            "alias",
            exp.TableAlias(
                this=exp.to_identifier(alias_name),
                columns=[exp.to_identifier(name) for name in alias_columns],
            ),
        )
        return derived

    @transformation
    def _replace_update_defaults_with_values(self, statement: exp.Update) -> None:
        """
        Transform the query:
            UPDATE x SET a = DEFAULT
        into:
            UPDATE x SET a = 42
        according to the table's default column values.
        """
        query = self.query
        child_table = resolve_cte_target_table(statement.this, statement) or statement.this
        table_query = query.object_mapping.lookup_table_query(child_table)
        if not table_query:
            return

        table_columns = table_query.get_column_defs()

        for left, right in self._extract_assignment_pairs(statement):
            if isinstance(right, (exp.Var, exp.Column)) and right.name.upper() == "DEFAULT":
                # Replace 'DEFAULT' with the associated column's default expression
                right.replace(
                    self._get_default_value(
                        expr=right,
                        column_name=left.name,
                        table_columns=table_columns,
                    )
                )

    def _extract_assignment_pairs(self, statement: exp.Update) -> t.Iterator[tuple[exp.Expr, exp.Expr]]:
        """
        Yield the (column, value) pairs of the SET assignments of an UPDATE, pairing each column of a tuple assignment with its value.

        Example:
            `SET a = 1, (b, c) = (2, DEFAULT)` -> `(a, 1)`, `(b, 2)`, `(c, DEFAULT)`
        """
        for expr in statement.expressions:
            if not isinstance(expr, exp.EQ):
                continue

            if isinstance(expr.left, exp.Column):
                yield expr.left, expr.right
            elif isinstance(expr.left, exp.Tuple) and isinstance(expr.right, exp.Tuple):
                # SET (a, b) = (1, DEFAULT): pair each column with its value
                yield from zip(expr.left.expressions, expr.right.expressions)

    @transformation
    def _rewrite_write_to_assignment(self, statement: exp.Update) -> None:
        """
        Transform the T-SQL partial update:
            UPDATE x SET a.WRITE('Hello', 0, 5)
        into:
            UPDATE x SET a = 'Hello'
        """
        if self.query.dialect != "tsql":
            return

        for expr in list(statement.expressions):
            if not (
                isinstance(expr, exp.Dot)
                and isinstance(expr.expression, exp.Anonymous)
                and expr.expression.name.upper() == "WRITE"
            ):
                continue

            target = expr.this if isinstance(expr.this, exp.Column) else exp.column(expr.this)
            value = expr.expression.expressions[0]
            expr.replace(exp.EQ(this=target.copy(), expression=value.copy()))

    @transformation
    def _add_information_from_merge(self, statement: exp.Update) -> exp.Update:
        """
        Transform a nested UPDATE (from a MERGE WHEN MATCHED branch) into a
        fully qualified UPDATE so it can be processed independently.
        """
        ctx = self._extract_merge_context(statement)
        if ctx is None:
            return statement

        if statement.args.get("from_"):
            # The statement is already populated
            return statement

        # Add the missing information to the UPDATE statement
        target = self.query.get_target_info().expression
        if isinstance(target, exp.Table):
            self.query.only = target.args.get("only", False)  # type: ignore

        update_expr = statement.table(self.query.get_target_info().expression).from_(ctx["using"]).where(ctx["on"])
        update_expr.set("returning", ctx["returning"])

        for cte in ctx["ctes"]:
            update_expr = update_expr.with_(cte.alias_or_name, as_=cte.this)

        statement.replace(update_expr)
        # The USING source was copied into FROM after VALUES was normalised, so convert its VALUES again
        normalize_values(self.query, update_expr)
        return update_expr
