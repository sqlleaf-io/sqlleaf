from sqlleaf.models.query import BlockQuery
from sqlleaf.processors.transformer.query.base import BaseQueryTransformer


class BlockTransformer(BaseQueryTransformer):
    """
    Transformer for BEGIN ... END blocks.
    """

    QUERY = BlockQuery
