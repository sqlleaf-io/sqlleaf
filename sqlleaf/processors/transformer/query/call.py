import logging

from sqlglot import exp

from sqlleaf.models.query import CallQuery
from sqlleaf.processors.transformer.query.base import BaseQueryTransformer

logger = logging.getLogger("sqlleaf")


class CallTransformer(BaseQueryTransformer[exp.Command]):
    QUERY = CallQuery
