from enum import StrEnum, auto


class QueryKind(StrEnum):
    ASSIGNMENT = auto()
    BLOCK = auto()
    CALL = auto()
    CASE = auto()
    COPY = auto()
    CTAS = auto()
    DATABASE = auto()
    DELETE = auto()
    DO = auto()
    EXCEPTION = auto()
    EXECUTE = auto()
    EXECUTE_DYNAMIC = auto()
    FETCH = auto()
    FOR_IN = auto()
    IF = auto()
    INSERT = auto()
    LOOP = auto()
    MERGE = auto()
    MULTITABLEINSERTS = auto()
    OPEN = auto()
    PERFORM = auto()
    PREPARE = auto()
    PROCEDURE = auto()
    PUT = auto()
    REPLACE = auto()
    RESET = auto()
    SCHEMA = auto()
    SELECT = auto()
    SELECT_INTO = auto()
    SEQUENCE = auto()
    SET = auto()
    STAGE = auto()
    TABLE = auto()
    TRIGGER = auto()
    TYPE = auto()
    UDF = auto()
    UNLOAD = auto()
    UPDATE = auto()
    USE = auto()
    VALUES = auto()
    VIEW = auto()
    WHILE = auto()


# Query classes
from sqlleaf.models.query.base_query import Query
from sqlleaf.models.query.block_query import BlockQuery
from sqlleaf.models.query.call_query import CallQuery
from sqlleaf.models.query.case_query import CaseQuery
from sqlleaf.models.query.copy_query import CopyQuery
from sqlleaf.models.query.ctas_query import CTASQuery
from sqlleaf.models.query.database_query import DatabaseQuery
from sqlleaf.models.query.declare_item_query import AssignmentQuery
from sqlleaf.models.query.delete_query import DeleteQuery
from sqlleaf.models.query.do_query import DoQuery
from sqlleaf.models.query.exception_query import ExceptionQuery
from sqlleaf.models.query.execute_dynamic_query import ExecuteDynamicQuery
from sqlleaf.models.query.execute_query import ExecuteQuery
from sqlleaf.models.query.fetch_query import FetchQuery
from sqlleaf.models.query.for_in_query import ForInQuery
from sqlleaf.models.query.holder import QueryHolder
from sqlleaf.models.query.if_query import IfQuery
from sqlleaf.models.query.insert_query import InsertQuery
from sqlleaf.models.query.loop_query import LoopQuery
from sqlleaf.models.query.merge_query import MergeQuery
from sqlleaf.models.query.multitable_insert_query import MultitableInsertQuery
from sqlleaf.models.query.open_query import OpenQuery
from sqlleaf.models.query.perform_query import PerformQuery
from sqlleaf.models.query.prepare_query import PrepareQuery
from sqlleaf.models.query.procedure_query import ProcedureQuery
from sqlleaf.models.query.put_query import PutQuery
from sqlleaf.models.query.replace_query import ReplaceQuery
from sqlleaf.models.query.reset_query import ResetQuery
from sqlleaf.models.query.schema_query import SchemaQuery
from sqlleaf.models.query.select_into_query import SelectIntoQuery
from sqlleaf.models.query.select_query import SelectQuery
from sqlleaf.models.query.sequence_query import SequenceQuery
from sqlleaf.models.query.set_query import SetQuery
from sqlleaf.models.query.stage_query import StageQuery
from sqlleaf.models.query.table_query import TableQuery
from sqlleaf.models.query.trigger_query import TriggerQuery
from sqlleaf.models.query.type_query import TypeQuery
from sqlleaf.models.query.unload_query import UnloadQuery
from sqlleaf.models.query.update_query import UpdateQuery
from sqlleaf.models.query.use_query import UseQuery
from sqlleaf.models.query.user_defined_function_query import UserDefinedFunctionQuery
from sqlleaf.models.query.values_query import ValuesQuery
from sqlleaf.models.query.view_query import ViewQuery
from sqlleaf.models.query.while_query import WhileQuery

__all__ = [
    "AssignmentQuery",
    "BlockQuery",
    "CallQuery",
    "CaseQuery",
    "CopyQuery",
    "CTASQuery",
    "DatabaseQuery",
    "DeleteQuery",
    "DoQuery",
    "ExceptionQuery",
    "ExecuteDynamicQuery",
    "ExecuteQuery",
    "FetchQuery",
    "ForInQuery",
    "IfQuery",
    "InsertQuery",
    "LoopQuery",
    "MergeQuery",
    "MultitableInsertQuery",
    "OpenQuery",
    "PerformQuery",
    "PrepareQuery",
    "ProcedureQuery",
    "PutQuery",
    "Query",
    "QueryHolder",
    "QueryKind",
    "ReplaceQuery",
    "ResetQuery",
    "SchemaQuery",
    "SelectIntoQuery",
    "SelectQuery",
    "SequenceQuery",
    "SetQuery",
    "StageQuery",
    "TableQuery",
    "UseQuery",
    "TriggerQuery",
    "TypeQuery",
    "UnloadQuery",
    "UpdateQuery",
    "UserDefinedFunctionQuery",
    "ValuesQuery",
    "ViewQuery",
    "WhileQuery",
]
