import typing as t

from sqlleaf.models.query.base import Query as Query
from sqlleaf.models.query.block import BlockQuery as BlockQuery
from sqlleaf.models.query.call import CallQuery as CallQuery
from sqlleaf.models.query.case import CaseQuery as CaseQuery
from sqlleaf.models.query.copy import CopyQuery as CopyQuery
from sqlleaf.models.query.ctas import CTASQuery as CTASQuery
from sqlleaf.models.query.database import DatabaseQuery as DatabaseQuery
from sqlleaf.models.query.declare_item import AssignmentQuery as AssignmentQuery
from sqlleaf.models.query.delete import DeleteQuery as DeleteQuery
from sqlleaf.models.query.do import DoQuery as DoQuery
from sqlleaf.models.query.exception_ import ExceptionQuery as ExceptionQuery
from sqlleaf.models.query.execute import ExecuteQuery as ExecuteQuery
from sqlleaf.models.query.execute_dynamic import ExecuteDynamicQuery as ExecuteDynamicQuery
from sqlleaf.models.query.fetch import FetchQuery as FetchQuery
from sqlleaf.models.query.for_in import ForInQuery as ForInQuery
from sqlleaf.models.query.holder import QueryHolder as QueryHolder
from sqlleaf.models.query.if_ import IfQuery as IfQuery
from sqlleaf.models.query.insert import InsertQuery as InsertQuery
from sqlleaf.models.query.loop import LoopQuery as LoopQuery
from sqlleaf.models.query.merge import MergeQuery as MergeQuery
from sqlleaf.models.query.multitable_insert import MultitableInsertQuery as MultitableInsertQuery
from sqlleaf.models.query.open import OpenQuery as OpenQuery
from sqlleaf.models.query.prepare import PrepareQuery as PrepareQuery
from sqlleaf.models.query.procedure import ProcedureQuery as ProcedureQuery
from sqlleaf.models.query.put import PutQuery as PutQuery
from sqlleaf.models.query.replace import ReplaceQuery as ReplaceQuery
from sqlleaf.models.query.reset import ResetQuery as ResetQuery
from sqlleaf.models.query.schema import SchemaQuery as SchemaQuery
from sqlleaf.models.query.select import SelectQuery as SelectQuery
from sqlleaf.models.query.select_into import SelectIntoQuery as SelectIntoQuery
from sqlleaf.models.query.perform import PerformQuery as PerformQuery
from sqlleaf.models.query.sequence import SequenceQuery as SequenceQuery
from sqlleaf.models.query.set import SetQuery as SetQuery
from sqlleaf.models.query.stage import StageQuery as StageQuery
from sqlleaf.models.query.table import TableQuery as TableQuery
from sqlleaf.models.query.use import UseQuery as UseQuery
from sqlleaf.models.query.trigger import TriggerQuery as TriggerQuery
from sqlleaf.models.query.type import TypeQuery as TypeQuery
from sqlleaf.models.query.unload import UnloadQuery as UnloadQuery
from sqlleaf.models.query.update import UpdateQuery as UpdateQuery
from sqlleaf.models.query.user_defined_function import FunctionParam as FunctionParam
from sqlleaf.models.query.user_defined_function import UserDefinedFunctionQuery as UserDefinedFunctionQuery
from sqlleaf.models.query.values import ValuesQuery as ValuesQuery
from sqlleaf.models.query.view import ViewQuery as ViewQuery
from sqlleaf.models.query.while_ import WhileQuery as WhileQuery

Q = t.TypeVar("Q", bound=Query)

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
    "FunctionParam",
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
    "Q",
    "Query",
    "QueryHolder",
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
