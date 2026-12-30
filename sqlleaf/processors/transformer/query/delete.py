"""
DeleteTransformer — handles DELETE statement transformations.
"""

from sqlglot import exp

from sqlleaf.models.query import DeleteQuery
from sqlleaf.processors.transformer.query.base import BaseQueryTransformer
from sqlleaf.util.log import transformation


class DeleteTransformer(BaseQueryTransformer[exp.Delete]):
    """Transformer for DELETE statements."""

    QUERY = DeleteQuery

    @transformation
    def transform(self, statement: exp.Delete) -> exp.Delete:
        _rewrite_top_to_limit(statement)
        _simplify_alias_target(statement)
        return statement


def _is_top_clause(table: exp.Expr) -> bool:
    """
    Whether a DELETE target is really the T-SQL `TOP (n)` clause, which sqlglot parses as a table named `TOP`.
    `TOP` is reserved in T-SQL, so an unquoted table with that name can only be the clause.
    """
    return isinstance(table, exp.Table) and not table.db and not table.this.quoted and table.name.upper() == "TOP"


def _rewrite_top_to_limit(statement: exp.Delete) -> None:
    """
    Replace the `TOP` pseudo-table sqlglot produces for a T-SQL `TOP (n)` clause of a DELETE with a `TOP(n)` function,
    which the generator prints right after `DELETE`. sqlglot's T-SQL generator cannot print a DELETE `limit` as `TOP`.

    Example:
        `DELETE TOP (1) FROM t1` -> `DELETE TOP(1) FROM t1`
    """
    tables = statement.args.get("tables") or []
    top_tables = [table for table in tables if _is_top_clause(table)]
    if top_tables:
        count = top_tables[0].args["alias"].columns[0]
        statement.set("tables", [exp.Anonymous(this="TOP", expressions=[exp.Literal.number(count.name)])])


def _simplify_alias_target(statement: exp.Delete) -> None:
    """
    Remove a T-SQL delete target that only names the alias of the DELETE's own table, as it adds nothing to the FROM table.

    Example:
        `DELETE a FROM t1 AS a JOIN t2 AS b ON a.id = b.id` -> `DELETE FROM t1 AS a JOIN t2 AS b ON a.id = b.id`
    """
    table = statement.this
    tables = statement.args.get("tables") or []
    if (
        isinstance(table, exp.Table)
        and table.alias
        and all(isinstance(t, exp.Table) and not t.db and t.name == table.alias for t in tables)
    ):
        statement.set("tables", None)
