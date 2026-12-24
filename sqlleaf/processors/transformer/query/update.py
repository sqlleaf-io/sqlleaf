"""
UpdateTransformer — handles UPDATE (and MERGE → UPDATE, ON CONFLICT) statement transformations.
"""

from sqlglot import exp

from sqlleaf.util.log import transformation
from sqlleaf import exception
from sqlleaf.models.query import UpdateQuery
from sqlleaf.processors.binder.relation import RelationBinder
from sqlleaf.processors.transformer.expressions import normalize_values
from sqlleaf.processors.transformer.query.base import BaseQueryTransformer


class UpdateTransformer(BaseQueryTransformer):
    """Transformer for UPDATE statements."""
    QUERY = UpdateQuery

    @transformation
    def transform(self, statement: exp.Insert) -> exp.Insert:
        statement = self._convert_on_conflict_to_update(statement)
        if isinstance(statement, (exp.Insert, exp.Update)):
            statement = self._add_information_from_merge(statement)
        if isinstance(statement, exp.Update):
            self._convert_update_defaults_to_values(statement)
            self._convert_write_to_assignment(statement)
            statement = self._convert_update_to_insert(statement)
        if isinstance(statement, (exp.Insert, exp.Merge, exp.Update, exp.Delete)):
            self._transform_inner_ctes(statement)
        return statement

    @transformation
    def _convert_on_conflict_to_update(self, statement: exp.OnConflict | exp.Update) -> exp.Update:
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
        if not isinstance(statement, exp.OnConflict):
            return statement

        # Note: this holder's `preprocess()`/`normalize_all_values()` only walks
        # descendants of `statement` (the OnConflict node itself), so it never sees the
        # sibling VALUES living under the ancestor Insert/Create's `.expression` in this
        # holder's own copy of the tree. That conversion must still happen here.
        parent_insert_expr = None
        values_alias_name: str | None = None
        parent = statement.parent
        parent_expr = statement.parent.expression

        binder: RelationBinder | None = None
        update_expr = exp.update(table=self.query.get_target_as_table())
        if parent_with := parent.args.get("with_"):
            update_expr.set("with_", parent_with.copy())
        parent_table = parent_expr.args.get("from_", None)
        if parent_table:
            update_expr = update_expr.from_(parent_table.this.copy())
            if joins := parent_expr.args.get("joins"):
                # The joined tables are needed to resolve the columns that EXCLUDED is replaced with
                update_expr.args["from_"].this.set("joins", [join.copy() for join in joins])

        if isinstance(parent_expr, exp.Values):
            # Capture the VALUES alias (used in MySQL: VALUES (...) AS <alias>) before we rewrite it
            alias_expr = parent_expr.args.get("alias")

            if alias_expr is not None:
                # exp.TableAlias typically exposes the alias via `.alias`; fallback to `.name` if needed
                values_alias_name = alias_expr.alias_or_name

            parent_insert_expr = normalize_values(self.query, parent)
            statement = parent_insert_expr.args["conflict"]

        elif isinstance(parent_expr, exp.Select):
            parent_insert_expr = parent


        # Rewrite the expressions in the UPDATE
        for eq_expr in list(statement.expressions):
            right_expr = eq_expr.right

            if self.query.dialect == "mysql" and isinstance(right_expr, exp.Anonymous) and right_expr.name.upper() == "VALUES":
                # Replace the VALUES() expression with its associated expression in the SELECT.
                # The inner column is a reference to the SELECT expression in the INSERT list, not the column itself.
                # e.g. INSERT INTO users (id, name) SELECT 'a', 'b' ... UPDATE SET name = VALUES(name)
                # would replace VALUES(name) with 'b'
                values_col = right_expr.expressions[0].name
                column_names = self._extract_insert_columns(parent, self.query.target_info.expression, include_system=False)
                if values_col not in column_names:
                    raise exception.MappingError(f"Column '{values_col}' does not exist in the expression list or the columns for table '{str(parent.this.this)}'")

                column_index = column_names.index(values_col)
                select_expr = parent_insert_expr.selects[column_index]
                new_expr = select_expr.copy()
                if parent_table:
                    binder = binder or RelationBinder(parent_insert_expr, self.query.object_mapping)
                    self._qualify_inlined_columns(select_expr, new_expr, binder)
                right_expr.replace(new_expr)

            for col in right_expr.find_all(exp.Column):
                # Transform any aliased columns into their correct expressions.
                # Examples:
                # - ON CONFLICT DO UPDATE ... EXCLUDED.col
                # - ON DUPLICATE KEY UPDATE ... new_alias.col
                # EXCLUDED and the MySQL VALUES alias name a pseudo-relation that is not in the query, so no symbol exists for them
                table_name = (col.table or "").upper()
                if table_name == "EXCLUDED" or (values_alias_name and col.table == values_alias_name):
                    insert_columns = self._extract_insert_columns(
                        parent, self.query.target_info.expression, include_system=False
                    )
                    if col.name not in insert_columns:
                        # The outer INSERT did not provide a value for this column; reference the existing column
                        col.replace(exp.column(col.name))
                    else:
                        # Set it to the unaliased expression from the outer INSERT/SELECT
                        select_expr = parent_insert_expr.selects[insert_columns.index(col.name)]
                        new_expr = select_expr.unalias().copy()

                        if parent_table:
                            binder = binder or RelationBinder(parent_insert_expr, self.query.object_mapping)
                            self._qualify_inlined_columns(select_expr.unalias(), new_expr, binder)

                        col.replace(new_expr)

        update_expr.set("expressions", statement.expressions)

        return update_expr

    @staticmethod
    def _qualify_inlined_columns(original: exp.Expr, inlined: exp.Expr, binder: RelationBinder) -> None:
        """
        Qualify the unqualified columns of an expression that was copied out of the INSERT's SELECT, so they
        still read the same relation once they are used in the UPDATE. `original` is still part of the INSERT.
        Columns inside a subquery of the copy keep resolving in that subquery.

        Example:
            For `INSERT .. SELECT UPPER(note) FROM s JOIN w ON ..` where only `w` has `note`, the copy
            `UPPER(note)` becomes `UPPER(w.note)`.
        """
        for source_col, col in zip(original.find_all(exp.Column), inlined.find_all(exp.Column)):
            if col.table or col.find_ancestor(exp.Select):
                continue
            if (relation := binder.find_column_relation(source_col)) is not None:
                col.set("table", exp.to_identifier(relation.name))

    @transformation
    def _convert_update_defaults_to_values(self, statement: exp.Update) -> None:
        """
        Transform the query:
            UPDATE x SET a = DEFAULT
        into:
            UPDATE x SET a = 42
        according to the table's default column values.
        """
        query = self.query
        child_table = query.get_target_as_table()
        table_query = query.object_mapping.lookup_table_query(table=child_table)
        if not table_query:
            return

        table_columns = table_query.get_column_defs()

        for expr in statement.expressions:
            if isinstance(expr, exp.EQ) and isinstance(expr.left, exp.Column):
                if (isinstance(expr.right, exp.Var) and expr.right.name.upper() == "DEFAULT") or (
                    isinstance(expr.right, exp.Column) and expr.right.name.upper() == "DEFAULT"
                ):
                    # Replace 'DEFAULT' with the associated column's default expression
                    self._replace_default_with_value(
                        expression=expr.right,
                        column_name=expr.left.name,
                        table_columns=table_columns,
                    )

    @transformation
    def _convert_write_to_assignment(self, statement: exp.Update) -> None:
        """
        Transform the T-SQL partial update:
            UPDATE x SET a.WRITE('Hello', 0, 5)
        into:
            UPDATE x SET a = 'Hello'
        """
        for expr in list(statement.expressions):
            if not (isinstance(expr, exp.Dot) and isinstance(expr.expression, exp.Anonymous)):
                continue
            if expr.expression.name.upper() != "WRITE":
                continue

            target = expr.this if isinstance(expr.this, exp.Column) else exp.column(expr.this)
            value = expr.expression.expressions[0]
            expr.replace(exp.EQ(this=target.copy(), expression=value.copy()))

    @transformation
    def _add_information_from_merge(self, statement: exp.Insert | exp.Update) -> exp.Insert | exp.Update:
        """
        UPDATE branch of _add_information_from_merge.

        Transform a nested UPDATE (from a MERGE WHEN MATCHED branch) into a
        fully qualified UPDATE so it can be processed independently.
        """
        if not isinstance(statement, exp.Update):
            return statement

        ctx = self._extract_merge_context(statement)
        if ctx is None:
            return statement

        using = ctx["using"]
        on = ctx["on"]
        returning = ctx["returning"]
        new_ctes = [{"alias": cte.alias_or_name, "as_": cte.this} for cte in ctx["ctes"]]

        # Add the missing information to the UPDATE statement
        target = self.query.target_info.expression
        if isinstance(target, exp.Table):
            self.query.only = target.args.get("only", False)  # type: ignore

        update_expr = statement.table(self.query.target_info.expression).from_(using).where(on)
        update_expr.set("returning", returning)

        for cte in new_ctes:
            update_expr = update_expr.with_(alias=cte["alias"], as_=cte["as_"])

        statement.replace(update_expr)
        return update_expr
