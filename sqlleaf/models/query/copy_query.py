from __future__ import annotations

import logging
import typing as t
from dataclasses import dataclass

from sqlglot import exp

from sqlleaf import exception
from sqlleaf.models.query import QueryKind
from sqlleaf.models.query.base_query import Query
from sqlleaf.processors.qualifier import qualifier
from sqlleaf.registry import mappings
from sqlleaf.typing import SourceInfo, TargetInfo
from sqlleaf.util import expression

logger = logging.getLogger("sqlleaf")


@dataclass(frozen=True)
class CopyQueryProperties:
    file_format: str = "TEXT"
    load_data: bool = True
    is_a_job: bool = False
    job_action: str = ""
    job_name: str = ""
    job_auto_run: bool = True

    @classmethod
    def from_expression(cls, expr: exp.Copy, source_info: SourceInfo, target_info: TargetInfo) -> CopyQueryProperties:
        """
        Extract the parameters of the COPY statement.

        For example,
            Input: "COPY FROM ... FORMAT AS CSV NOLOAD"
            Params: ["FORMAT AS CSV", "NOLOAD"]
        """
        params_dict: dict[str, t.Any] = {}

        params_list = []
        # Filter for the parameters we need
        for param in expr.args.get("params", []):
            if isinstance(param, exp.CopyParameter) and isinstance(param.this, exp.Var):
                params_list.append(param)

        for i, param in enumerate(params_list):
            param_name = param.this.name.upper()
            if param_name == "FORMAT":
                params_dict["file_format"] = str(param.expression)
            elif param_name == "NOLOAD":
                params_dict["load_data"] = False
            elif param_name == "JOB":
                params_dict["is_a_job"] = True
                try:
                    # COPY <command> JOB CREATE <name>
                    job_command = params_list[i + 1].this.name.upper()
                    job_name = params_list[i + 1].expression.name
                    params_dict["job_action"] = job_command
                    params_dict["job_name"] = job_name
                except IndexError:
                    message = "Missing one or more parameters to follow expression 'COPY .. JOB'"
                    raise exception.SqlLeafException(message=message)
            elif param_name == "AUTO":
                # COPY <command> JOB CREATE <name> AUTO ON | OFF
                params_dict["job_auto_run"] = str(param.expression) == "ON"
        return cls(**params_dict)

    @property
    def is_active(self) -> bool:
        """
        An active COPY query is one that has lineage.
        It is either:
        - a regular COPY query
        - a JOB that is either 'RUN' or 'CREATE and AUTO=ON'
        Otherwise (e.g. `COPY JOB LIST`) it is not.
        """
        if not self.is_a_job and self.load_data:
            return True
        if self.job_action == "RUN":
            return True
        if self.job_auto_run and self.job_action == "CREATE":
            return True
        return False


class CopyQuery(Query[exp.Copy]):
    KIND = QueryKind.COPY

    source_info: SourceInfo
    target_info: TargetInfo

    def __init__(
        self, statement: exp.Copy, dialect: str, object_mapping: mappings.ObjectMapping, statement_index: int
    ) -> None:
        source, target = self.get_source_and_target_expressions(statement, dialect)

        if dialect == "snowflake":
            expression.rename_if_stage(source, target)

        qualifier.qualify_and_annotate(source, dialect, object_mapping)

        source_type = self._determine_expression_type(source, dialect)
        target_type = self._determine_expression_type(target, dialect)

        super().__init__(
            dialect=dialect,
            statement=statement,
            statement_index=statement_index,
            object_mapping=object_mapping,
            source_info=SourceInfo(expression=source, type=source_type),
            target_info=TargetInfo(expression=target, type=target_type),
        )
        self.parameters = self.get_params(statement)

    def get_params(self, statement: exp.Copy) -> CopyQueryProperties:
        return CopyQueryProperties.from_expression(statement, self.source_info, self.target_info)

    def is_query_active(self) -> bool:
        logger.debug(self.parameters)
        return self.parameters.is_active

    def get_source_and_target_expressions(self, expr: exp.Copy, dialect: str) -> tuple[exp.Expr, exp.Expr]:
        """
        Determine the source and target expressions of the query.
        """
        if dialect in ["postgres", "redshift"]:
            # Postgres treats STDOUT and STDIN the same

            if expr.args["kind"]:
                # COPY X FROM STDOUT/STDIN
                source = expr.args["files"][0]
                target = expr.args["this"]
                if isinstance(target, exp.Schema):
                    target = target.this
            else:
                # COPY X TO STDOUT/STDIN
                source = expr.args["this"]
                target = expr.args["files"][0]
                if isinstance(source, exp.Schema):
                    source = source.this

        elif dialect == "snowflake":
            source = expr.args["files"][0]
            target = expr.args["this"]

        # It may be a subquery
        source = source.unnest()
        target = target.unnest()

        return source, target
