from enum import StrEnum, auto


class NodeKind(StrEnum):
    ARRAY = auto()
    COLUMN = auto()
    DYNAMODB = auto()
    FUNCTION = auto()
    INTERVAL = auto()
    JSONPATH = auto()
    LITERAL = auto()
    NULL = auto()
    PIVOT = auto()
    UNPIVOT = auto()
    PROGRAM = auto()
    ROW = auto()
    SEQUENCE = auto()
    SERIES = auto()
    STAR = auto()
    STREAM = auto()
    UDF = auto()
    VAR = auto()
    VARIABLE = auto()
    WINDOW = auto()


# Base classes
from sqlleaf.models.node.edges import EdgeCategory
from sqlleaf.models.node.base_node import EdgeAttributes
from sqlleaf.models.node.base_node import GraphAttributes
from sqlleaf.models.node.base_node import NodeAttributes

# Node classes
from sqlleaf.models.node.array_node import ArrayNode
from sqlleaf.models.node.column_node import ColumnNode, FileColumnNode, StageColumnNode
from sqlleaf.models.node.dynamodb_node import DynamoDbNode
from sqlleaf.models.node.function_node import FunctionNode
from sqlleaf.models.node.interval_node import IntervalNode
from sqlleaf.models.node.json_node import JsonPathNode
from sqlleaf.models.node.literal_node import LiteralNode
from sqlleaf.models.node.null_node import NullNode
from sqlleaf.models.node.pivot_node import PivotNode, UnpivotNode
from sqlleaf.models.node.program_node import ProgramNode
from sqlleaf.models.node.row_node import RowNode
from sqlleaf.models.node.sequence_node import SequenceNode
from sqlleaf.models.node.series_node import SeriesNode
from sqlleaf.models.node.star_node import StarNode
from sqlleaf.models.node.stream_node import StreamNode
from sqlleaf.models.node.user_defined_function_node import UserDefinedFunctionNode
from sqlleaf.models.node.var_node import VarNode
from sqlleaf.models.node.variable_node import VariableNode
from sqlleaf.models.node.window_node import WindowNode

TargetNodeType = ColumnNode | DynamoDbNode | FileColumnNode | StageColumnNode | StreamNode | ProgramNode

NODE_KINDS_WITH_PARAMETERS = (NodeKind.FUNCTION, NodeKind.UDF, NodeKind.SERIES, NodeKind.ARRAY, NodeKind.ROW)

__all__ = [
    "ArrayNode",
    "EdgeAttributes",
    "EdgeCategory",
    "FileColumnNode",
    "FunctionNode",
    "GraphAttributes",
    "IntervalNode",
    "JsonPathNode",
    "LiteralNode",
    "NODE_KINDS_WITH_PARAMETERS",
    "NodeAttributes",
    "NodeKind",
    "NullNode",
    "PivotNode",
    "ProgramNode",
    "RowNode",
    "SequenceNode",
    "SeriesNode",
    "StageColumnNode",
    "StarNode",
    "StreamNode",
    "TargetNodeType",
    "UnpivotNode",
    "UserDefinedFunctionNode",
    "VarNode",
    "VariableNode",
    "WindowNode",
    "ColumnNode",
    "DynamoDbNode",
]
