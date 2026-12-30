import sqlglot
from sqlglot import exp

from sqlleaf.models.query import ReplaceQuery
from sqlleaf.processors.transformer.expressions import normalize_values
from sqlleaf.processors.transformer.query.insert import InsertTransformer
from sqlleaf.util.log import transformation


class ReplaceTransformer(InsertTransformer):
    """Transformer for REPLACE statements."""

    QUERY = ReplaceQuery

    @transformation
    def transform(self, statement: exp.Expr) -> exp.Insert:
        # Transform REPLACE to INSERT
        expression = statement.args.get("expression")
        new_sql = f"INSERT {expression.this}" if expression else "INSERT"
        statement = sqlglot.parse_one(new_sql, dialect=self.query.dialect)

        # This newly-parsed statement never went through preprocess(), so it hasn't
        # had DEFAULT VALUES expansion or VALUES->SELECT normalization applied yet.
        if isinstance(statement, exp.Insert):
            self._replace_insert_defaults_with_values(statement)

        statement = normalize_values(self.query, statement)
        assert isinstance(statement, exp.Insert)

        return super().transform(statement)
