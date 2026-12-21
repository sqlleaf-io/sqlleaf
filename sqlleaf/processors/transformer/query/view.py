"""
ViewTransformer — handles CREATE VIEW statement transformations.
"""

from sqlglot import exp

from sqlleaf.util.log import transformation
from sqlleaf.models.query import ViewQuery
from sqlleaf.processors.qualifier import expander
from sqlleaf.processors.transformer.query.base import BaseQueryTransformer
from sqlleaf.processors.typing.type_annotator import annotate_statement


class ViewTransformer(BaseQueryTransformer):
    """Transformer for CREATE VIEW statements."""
    QUERY = ViewQuery

    @transformation
    def postprocess(self, statement: exp.Create) -> exp.Create:
        statement = super().postprocess(statement)
        expander.rename_selects_to_target_columns(statement, self.query.dialect, self.query.object_mapping)
        annotate_statement(statement, self.query.object_mapping)
        return statement
