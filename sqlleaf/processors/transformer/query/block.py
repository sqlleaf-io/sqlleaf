from sqlleaf.dialects.plpgsql import pgexp
from sqlleaf.models.query import BlockQuery
from sqlleaf.processors.transformer.query.base import BaseQueryTransformer


class BlockTransformer(BaseQueryTransformer[pgexp.PGBlock]):
    """
    Transformer for BEGIN ... END blocks.
    """

    QUERY = BlockQuery
