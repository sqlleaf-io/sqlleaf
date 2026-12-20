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
from sqlleaf.models.node.edges import EdgeCategory as EdgeCategory
from sqlleaf.models.node.base_node import EdgeAttributes as EdgeAttributes
from sqlleaf.models.node.base_node import GraphAttributes as GraphAttributes
from sqlleaf.models.node.base_node import NodeAttributes as NodeAttributes

# Node classes
from sqlleaf.models.node.array_node import ArrayNode as ArrayNode
from sqlleaf.models.node.column_node import ColumnNode as ColumnNode
from sqlleaf.models.node.column_node import FileColumnNode as FileColumnNode
from sqlleaf.models.node.column_node import StageColumnNode as StageColumnNode
from sqlleaf.models.node.dynamodb_node import DynamoDbNode as DynamoDbNode
from sqlleaf.models.node.function_node import FunctionNode as FunctionNode
from sqlleaf.models.node.interval_node import IntervalNode as IntervalNode
from sqlleaf.models.node.json_node import JsonPathNode as JsonPathNode
from sqlleaf.models.node.literal_node import LiteralNode as LiteralNode
from sqlleaf.models.node.null_node import NullNode as NullNode
from sqlleaf.models.node.pivot_node import PivotNode as PivotNode
from sqlleaf.models.node.pivot_node import UnpivotNode as UnpivotNode
from sqlleaf.models.node.program_node import ProgramNode as ProgramNode
from sqlleaf.models.node.row_node import RowNode as RowNode
from sqlleaf.models.node.sequence_node import SequenceNode as SequenceNode
from sqlleaf.models.node.series_node import SeriesNode as SeriesNode
from sqlleaf.models.node.star_node import StarNode as StarNode
from sqlleaf.models.node.stream_node import StreamNode as StreamNode
from sqlleaf.models.node.user_defined_function_node import UserDefinedFunctionNode as UserDefinedFunctionNode
from sqlleaf.models.node.var_node import VarNode as VarNode
from sqlleaf.models.node.variable_node import VariableNode as VariableNode
from sqlleaf.models.node.window_node import WindowNode as WindowNode

TargetNodeType = ColumnNode | DynamoDbNode | FileColumnNode | StageColumnNode | StreamNode | ProgramNode
