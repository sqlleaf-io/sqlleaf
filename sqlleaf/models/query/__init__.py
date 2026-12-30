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
from sqlleaf.models.query.base_query import Query as Query
from sqlleaf.models.query.block_query import BlockQuery as BlockQuery
from sqlleaf.models.query.call_query import CallQuery as CallQuery
from sqlleaf.models.query.case_query import CaseQuery as CaseQuery
from sqlleaf.models.query.copy_query import CopyQuery as CopyQuery
from sqlleaf.models.query.ctas_query import CTASQuery as CTASQuery
from sqlleaf.models.query.database_query import DatabaseQuery as DatabaseQuery
from sqlleaf.models.query.declare_item_query import AssignmentQuery as AssignmentQuery
from sqlleaf.models.query.delete_query import DeleteQuery as DeleteQuery
from sqlleaf.models.query.do_query import DoQuery as DoQuery
from sqlleaf.models.query.exception_query import ExceptionQuery as ExceptionQuery
from sqlleaf.models.query.execute_dynamic_query import ExecuteDynamicQuery as ExecuteDynamicQuery
from sqlleaf.models.query.execute_query import ExecuteQuery as ExecuteQuery
from sqlleaf.models.query.fetch_query import FetchQuery as FetchQuery
from sqlleaf.models.query.for_in_query import ForInQuery as ForInQuery
from sqlleaf.models.query.holder import QueryHolder as QueryHolder
from sqlleaf.models.query.if_query import IfQuery as IfQuery
from sqlleaf.models.query.insert_query import InsertQuery as InsertQuery
from sqlleaf.models.query.loop_query import LoopQuery as LoopQuery
from sqlleaf.models.query.merge_query import MergeQuery as MergeQuery
from sqlleaf.models.query.multitable_insert_query import MultitableInsertQuery as MultitableInsertQuery
from sqlleaf.models.query.open_query import OpenQuery as OpenQuery
from sqlleaf.models.query.perform_query import PerformQuery as PerformQuery
from sqlleaf.models.query.prepare_query import PrepareQuery as PrepareQuery
from sqlleaf.models.query.procedure_query import ProcedureQuery as ProcedureQuery
from sqlleaf.models.query.put_query import PutQuery as PutQuery
from sqlleaf.models.query.replace_query import ReplaceQuery as ReplaceQuery
from sqlleaf.models.query.reset_query import ResetQuery as ResetQuery
from sqlleaf.models.query.schema_query import SchemaQuery as SchemaQuery
from sqlleaf.models.query.select_into_query import SelectIntoQuery as SelectIntoQuery
from sqlleaf.models.query.select_query import SelectQuery as SelectQuery
from sqlleaf.models.query.sequence_query import SequenceQuery as SequenceQuery
from sqlleaf.models.query.set_query import SetQuery as SetQuery
from sqlleaf.models.query.stage_query import StageQuery as StageQuery
from sqlleaf.models.query.table_query import TableQuery as TableQuery
from sqlleaf.models.query.trigger_query import TriggerQuery as TriggerQuery
from sqlleaf.models.query.type_query import TypeQuery as TypeQuery
from sqlleaf.models.query.unload_query import UnloadQuery as UnloadQuery
from sqlleaf.models.query.update_query import UpdateQuery as UpdateQuery
from sqlleaf.models.query.use_query import UseQuery as UseQuery
from sqlleaf.models.query.user_defined_function_query import UserDefinedFunctionQuery as UserDefinedFunctionQuery
from sqlleaf.models.query.values_query import ValuesQuery as ValuesQuery
from sqlleaf.models.query.view_query import ViewQuery as ViewQuery
from sqlleaf.models.query.while_query import WhileQuery as WhileQuery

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
