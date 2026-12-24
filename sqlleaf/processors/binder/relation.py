from __future__ import annotations

import os
from dataclasses import dataclass
from functools import cached_property

import sqlglot
from sqlglot import exp
from sqlglot.dialects.dialect import Dialect
from sqlglot.optimizer import build_scope, normalize_identifiers
from sqlglot.optimizer.annotate_types import annotate_types
from sqlglot.optimizer.resolver import Resolver
from sqlglot.optimizer.scope import Scope, traverse_scope

from sqlleaf import exception
from sqlleaf.exception import StaleBindingError
from sqlleaf.mappings import ObjectMapping
from sqlleaf.processors.qualifier import qualifier
from sqlleaf.processors.qualifier.functions import qualify_function_columns
from sqlleaf.typing import NameKind
from sqlleaf.util import expression as ex
from sqlleaf.util.scope import _enclosing_scopes, find_source_scope


@dataclass(eq=False)
class RelationSymbol:
    """
    A relation is a named source of rows (e.g. a table, CTE, derived table, VALUES, function, ...) which is exposed
    from a FROM expression using an alias.

    Example:
        For `SELECT p.a FROM (SELECT 1 AS a, 2 AS b) p`, the symbol `p` has columns `["a", "b"]`.
    """

    # The alias under which the relation is exposed in its scope
    name: str
    # The scope whose FROM clause exposes the relation
    scope: Scope
    # The underlying source: a Table, a CTE/derived table Scope, or another expression such as a function
    relation: exp.Expr | Scope
    # The ordered output column names, or None when they are unknown
    columns: list[str] | None

    @property
    def projections(self) -> list[exp.Expr] | None:
        """
        Get the select list that defines a CTE or derived table, and None for other relations.

        Example: for `FROM (SELECT ROW(1, 2) AS p) s`, the symbol `s` has projections `[ROW(1, 2) AS p]`.
        """
        if isinstance(self.relation, Scope) and isinstance(self.relation.expression, exp.Select):
            return self.relation.expression.expressions
        return None

    @property
    def definition(self) -> exp.CTE | exp.Subquery | exp.Lateral | None:
        """
        Get the expression that defines a CTE or derived table (it carries the alias and alias column list),
        and None for other relations.

        Example: for `FROM (SELECT 1) AS s(x)`, the symbol `s` has the definition `(SELECT 1) AS s(x)`.
        """
        if not isinstance(self.relation, Scope):
            return None

        expression = self.relation.expression
        if isinstance(expression, exp.Lateral):
            return expression

        return expression.parent if isinstance(expression.parent, (exp.CTE, exp.Subquery)) else None

    @property
    def source(self) -> exp.Expr | None:
        """
        Get the `scope.references` entry of a symbol's alias.

        Example: for the symbol `s` of `FROM (SELECT 1 AS a) s`, this is the `SELECT 1 AS a` query.
        """
        return dict(self.scope.references).get(self.name)


@dataclass(eq=False)
class NameBinding:
    """
    Represents what a bare name means, and the relation it points at.

    Example: for `SELECT p FROM items p`, `p` is an ALIAS binding to the symbol `items p`.
    """

    kind: NameKind

    # The relation exposing the column (COLUMN) or named by the name (ALIAS), and None when AMBIGUOUS.
    symbol: RelationSymbol | None = None


class RelationBinder:
    """
    Resolves the relations a statement exposes and records each as a RelationSymbol, instead of every
    transformation re-deriving them from alias spellings.

    A copy of the statement is normalized, annotated and qualified once, lazily on the first request for
    a column list. Each symbol's columns are then read from sqlglot's Resolver over that copy, so the
    original statement is never changed.

    Example:
        Given query `SELECT t.* FROM t`, `RelationBinder(statement, mapping).lookup("t", scope).columns` gives `["a", "b"]`
    """

    def __init__(self, statement: exp.Expr, mapping: ObjectMapping) -> None:
        self.statement = statement
        self.mapping = mapping
        self._symbols: dict[tuple[int, str], RelationSymbol] = {}
        self._resolvers: dict[int, Resolver | None] = {}
        self._snapshot_shape: int | None = None

    @cached_property
    def scopes(self) -> dict[int, Scope]:
        """
        Get the Scope of every query in the statement, keyed by the id of the scope's expression.

        Example: for `SELECT p.x FROM (SELECT 1 AS x) p`, there are two scopes: the outer `SELECT`, and the
        derived table `SELECT 1 AS x`. `scopes[id(statement)]` is the outer scope, and its `selected_sources`
        maps the alias `p` to the derived table.

        Example: `UPDATE t SET (a, b) = ROW((p).*) FROM items p` has a scope that sees both `t` and `p`.
        """
        statement = self.statement
        scopes = {id(scope.expression): scope for scope in traverse_scope(statement)}
        merge = statement if isinstance(statement, exp.Merge) else statement.find_ancestor(exp.Merge)

        if merge is not None:
            dml, source = merge, merge.args["using"]
        elif isinstance(statement, exp.Update):
            dml, source = statement, statement.this
        else:
            dml = source = None

        if dml is not None:
            # sqlglot only scopes the FROM/USING relation, not the assignment or action.
            probe = exp.select().from_(source.copy(), copy=False)
            if isinstance(dml, exp.Update) and (from_ := dml.args.get("from_")):
                from_items = [from_.this, *(join.this for join in from_.this.args.get("joins") or [])]
                if source.alias_or_name in {item.alias_or_name for item in from_items}:
                    # T-SQL repeats the target in the FROM clause (`UPDATE t1 .. FROM t1 JOIN t2`), where it is the same item
                    probe = exp.select().from_(from_.this.copy(), copy=False)
                else:
                    probe.set("joins", [exp.Join(this=from_.this.copy())])

            if with_ := dml.args.get("with_"):
                probe.set("with_", with_.copy())

            scopes[id(dml)] = build_scope(probe)

        return scopes

    def refresh(self) -> None:
        """
        Discard the qualified copies and symbols so the next lookup sees the statement as it is now.
        Call it after a rewrite that changes what a relation exposes. A rewrite that only swaps nodes and keeps
        every relation's columns, such as `s.name` -> `name(s.*)`, does not need it.

        Example: after `VALUES (p.*)` is expanded to `VALUES (p.a, p.b)`, the VALUES relation has two columns.

        # TODO: remove/replace this so that callers don't need to remember to call this after a mutation
        """
        self._symbols.clear()
        self._resolvers = {}
        self._snapshot_shape = None
        self.__dict__.pop("scopes", None)

    def _check_fresh(self) -> None:
        """
        A function to help with debugging; raises if a relation's shape changed since the snapshot
        was taken and `refresh()` was not called.

        Example: expanding `VALUES (p.*)` to `VALUES (p.a, p.b)` without `refresh()` fails the next lookup.
        """
        if self._snapshot_shape is None or not _is_checking():
            return

        if _get_shape(self.statement) != self._snapshot_shape:
            raise StaleBindingError(
                f"Relation shape changed since the binder snapshot; call refresh() after the rewrite: "
                f"{self.statement.sql(dialect=self.mapping.dialect)}"
            )

    def owner_of(self, node: exp.Expr) -> RelationSymbol | None:
        """
        Find the relation that a node is part of: the nearest enclosing CTE, or derived table or LATERAL in table
        position. Scalar subqueries are skipped. The result is None outside any such relation, and for a CTE that
        nothing reads. A CTE read under several aliases gives the first of them.

        Example: for `x` in `FROM (SELECT (SELECT 1) AS x) AS q`, the owner is the derived table `q`.
        """
        definition = _find_enclosing_definition(node)
        if definition is None:
            return None

        # The body is matched by identity, so a derived table without an alias is found too
        body = definition if isinstance(definition, exp.Lateral) else definition.this
        if isinstance(definition, exp.CTE):
            readers = list(self.scopes.values())
        else:
            reader = ex.find_enclosing_scope(definition.parent, self.scopes)
            readers = [] if reader is None else [reader]

        for scope in readers:
            for alias, (_, relation) in scope.selected_sources.items():
                if isinstance(relation, Scope) and relation.expression is body:
                    return self.lookup(alias, scope)
        return None

    def lookup(self, alias: str, scope: Scope) -> RelationSymbol | None:
        """
        Find the relation named `alias`, walking out through correlated parent scopes.

        Example: in `SELECT (SELECT p.x) FROM items p`, looking up `p` from the inner scope finds `items p`.
        """
        self._check_fresh()
        owner = find_source_scope(alias, scope)
        if owner is None:
            return None

        key = (id(owner.expression), alias)
        if key not in self._symbols:
            node, relation = owner.selected_sources[alias]
            node = node.parent if isinstance(node.parent, exp.Subquery) else node
            columns = self._get_columns(owner, alias, node, relation)
            self._symbols[key] = RelationSymbol(alias, owner, relation, columns)

        return self._symbols[key]

    def is_null_extended(self, alias: str, scope: Scope) -> bool:
        """
        Check whether the visible source can be null-extended by an outer join in this scope.

        `scope` must be one of the binder's scopes.

        Example: In `FROM t q LEFT JOIN t p ON FALSE`, `p` is nullable and `q` is not.
        """
        owner = find_source_scope(alias, scope)
        if owner is None:
            return False
        _, nullable = _get_join_sources(owner.expression)
        return alias in nullable

    def find_relation_of(self, column: exp.Column) -> RelationSymbol | None:
        """
        Find the relation a column reads from, or None when that is unknown or ambiguous.

        A qualified column is looked up by its table alias. A bare column is resolved the way `resolve_name` resolves
        a name, and only a COLUMN binding counts: it belongs to the nearest scope in which exactly one source exposes
        its name. A source with unknown columns does not hide a column that another source in that scope exposes.
        Pseudocolumns are not handled here; see `find_pseudocolumn_owner`.

        Example: in `SELECT r FROM (SELECT 1 AS r) s, (SELECT 2 AS q) u`, `r` reads from `s`.
        """
        scope = ex.find_enclosing_scope(column, self.scopes)
        if scope is None:
            return None

        if column.table:
            return self.lookup(column.table, scope)

        binding = self.resolve_name(column.name, scope, within=column)
        return binding.symbol if binding is not None and binding.kind is NameKind.COLUMN else None

    def find_pseudocolumn_owner(self, column: exp.Column) -> RelationSymbol | None:
        """
        Find the table that a bare pseudocolumn (`xmin`) belongs to: the nearest scope that has tables, since only
        tables have pseudocolumns. The answer is None when that scope has several tables, or when no scope has one.

        Example: in `SELECT xmin FROM (SELECT 1 AS r) s, items i`, `xmin` belongs to `i`.
        """
        for scope in _enclosing_scopes(ex.find_enclosing_scope(column, self.scopes)):
            tables = [
                alias
                for alias, (_, source) in scope.selected_sources.items()
                if isinstance(source, exp.Table) and isinstance(source.this, exp.Identifier)
            ]
            if tables:
                return self.lookup(tables[0], scope) if len(tables) == 1 else None
        return None

    def find_target_relation(self) -> RelationSymbol | None:
        """
        Find the relation that the statement's UPDATE modifies, as seen by the columns of its SET and FROM clauses.
        The result is None when the statement is not an UPDATE of a table.

        Example: in `UPDATE v SET c = o.a FROM other o`, the target is `v`; compare it with `find_relation_of(col)`
        to tell the target's columns from those of `other o`.
        """
        scope = self.scopes.get(id(self.statement))
        target = self.statement.this if isinstance(self.statement, exp.Update) else None
        if scope is None or not isinstance(target, exp.Table):
            return None
        return self.lookup(target.alias_or_name, scope)

    def lookup_from(self, name: str, node: exp.Expr) -> RelationSymbol | None:
        """
        Find the relation that an alias names when it is used from `node`, or None when unknown. `node` is either
        an expression inside the statement, or the expression of a scope. A scope expression finds its own scope,
        so this also answers for a column the generator built itself, which is not part of the statement.

        Example: in `SELECT string_agg(r) FROM items r`, looking up `r` from the function finds `items r`.
        Example: for a generated `p.first_name` read in `SELECT .. FROM items p`, looking up `p` from that SELECT
        finds `items p`.
        """
        scope = ex.find_enclosing_scope(node, self.scopes)
        return None if scope is None else self.lookup(name, scope)

    def find_table_column_source(self, expr: exp.TableColumn) -> tuple[exp.Expr | None, RelationSymbol | None]:
        """
        Find the FROM item that a table-valued name such as `string_agg(my_table)` refers to, and the binder's
        relation for it. The qualifier creates these names inside the statement, so they are looked up from their
        position in it.

        Example: in `SELECT string_agg(r) FROM items r`, the source of `r` is the `items r` Table.
        """
        symbol = self.lookup_from(expr.name, expr)
        if not symbol:
            return None, None
        return symbol.source, symbol

    def find_column_source(self, expr: exp.Column, scope: Scope) -> tuple[exp.Expr | None, RelationSymbol | None]:
        """
        Find the FROM item that a column reads from, and the binder's relation for it. A column the generator
        built itself is looked up from the scope it is read in; one without a scope has no source.

        Example: in `SELECT r.x FROM items r`, the source of `r.x` is the `items r` Table.
        """
        if expr.root() is self.statement:
            symbol = self.find_relation_of(expr)
        elif isinstance(scope, Scope) and expr.table:
            symbol = self.lookup_from(expr.table, scope.expression)
        else:
            symbol = None

        source_table = symbol.source if symbol else None
        if source_table and not isinstance(
            source_table,
            (exp.Table, exp.Subquery, exp.Select, exp.SetOperation, exp.Lateral, exp.Unnest),
        ):
            raise exception.GeneratorError(message=f"Unexpected source type: {type(source_table)}")

        return source_table, symbol

    def find_defining_relation(self, column: exp.Column) -> RelationSymbol | None:
        """
        Find the relation that defines a column's value, following `*` and plain column pass-throughs of CTEs
        and derived tables inward. Returns None when that is unknown or ambiguous.

        Example: in `WITH c AS (SELECT 1 AS r) SELECT d.r FROM (SELECT * FROM c) d`, `d.r` is defined by `c`.
        """
        symbol = self.find_relation_of(column)
        while symbol is not None and isinstance(symbol.relation, Scope):
            select = symbol.relation.expression
            if not isinstance(select, exp.Select):
                return None

            projection = next((p for p in select.expressions if p.alias_or_name == column.name), None)
            if projection is not None:
                inner = projection.unalias()
                if not isinstance(inner, exp.Column) or inner.is_star:
                    return symbol
                symbol = self.find_relation_of(inner)
                continue

            symbol = self._follow_star(symbol, column)
        return symbol

    def _follow_star(self, symbol: RelationSymbol, column: exp.Column) -> RelationSymbol | None:
        """
        Step through the single `*` of a query's projections to the relation that supplies `column`, or None when
        there is not exactly one star or the supplier is unknown or ambiguous.

        Example: for `d` in `FROM (SELECT * FROM c) d`, following `r` gives `c`; for `SELECT t.*, u.*` it gives None.
        """
        scope = symbol.relation
        stars = [p for p in scope.expression.expressions if p.is_star]
        if len(stars) != 1:
            return None

        qualifier = stars[0].table if isinstance(stars[0], exp.Column) else ""
        if qualifier:
            return self.lookup(qualifier, scope)

        candidates = [self.lookup(alias, scope) for alias in scope.selected_sources]
        candidates = [c for c in candidates if c.columns is None or column.name in c.columns]
        if len(candidates) != 1 or candidates[0].columns is None:
            return None

        return candidates[0]

    def resolve_name(self, name: str, scope: Scope, within: exp.Expr | None = None) -> NameBinding | None:
        """
        Decide what a bare name refers to, walking out through correlated parent scopes. One rule, in this order,
        per scope:
        1. a column exposed by exactly one FROM item is a COLUMN; by several, AMBIGUOUS;
        2. otherwise a FROM item named `name` is an ALIAS (a whole row);
        3. otherwise a FROM item with unknown columns makes the name AMBIGUOUS;
        4. otherwise the name belongs to a parent scope, and None is returned if no scope claims it.

        A column wins over a whole-row alias, as in PostgreSQL. A FROM item with unknown columns never claims
        the name as a column; it only makes an otherwise unclaimed name ambiguous.

        `within` is the expression being resolved. A derived table or LATERAL subquery that contains it cannot
        supply its own columns to it, so those are skipped.

        Example: in `SELECT p FROM items p`, `p` is an ALIAS; in `SELECT p FROM (SELECT 1 AS p) s, items p`,
        `p` is the COLUMN of `s`.
        """
        if not isinstance(scope.expression, exp.Query):
            # A joined FROM item (`UPDATE .. FROM r JOIN o`) is scoped on its own, but it can't be qualified alone.
            # Names inside it resolve against the statement's row scope, which sees every FROM item.
            scope = ex.find_enclosing_scope(scope.expression.parent, self.scopes) or scope

        for current in _enclosing_scopes(scope):
            owners, unknown = [], False

            for alias in current.selected_sources:
                symbol = self.lookup(alias, current)
                if within is not None and isinstance(symbol.relation, Scope):
                    if ex.find_enclosing_scope(within, {id(symbol.relation.expression): symbol}) is not None:
                        continue

                if symbol.columns is None:
                    unknown = True
                elif name in symbol.columns:
                    owners.append(symbol)

            if owners:
                return NameBinding(NameKind.COLUMN, owners[0]) if len(owners) == 1 else NameBinding(NameKind.AMBIGUOUS)
            if name in current.selected_sources:
                return NameBinding(NameKind.ALIAS, self.lookup(name, current))
            if unknown:
                return NameBinding(NameKind.AMBIGUOUS)

        return None

    def find_row_alias(self, argument: exp.Expr, scope: Scope) -> tuple[exp.Identifier | None, RelationSymbol | None] | None:
        """
        Find the FROM item that an expression names as a whole row, with the identifier that spells it. The answer
        is None when the expression is not a whole-row reference, or when a column of that name wins over the alias.

        A `TableColumn` and a starred column (`p.*`) name their relation directly. A bare column is a whole row only
        when `resolve_name` says it is an alias, so a real column of the same name is not mistaken for it.

        Example: in `SELECT name(p) FROM items p`, the argument `p` is the whole row of `items p`; in
        `SELECT p FROM (SELECT 1 AS p) s, items p` it is the column of `s`, so the answer is None.
        """
        if isinstance(argument, exp.TableColumn):
            identifier = argument.this
        elif isinstance(argument, exp.Column) and argument.is_star:
            identifier = argument.args.get("table")
        elif isinstance(argument, exp.Column) and not argument.table:
            binding = self.resolve_name(argument.name, scope, within=argument)
            if binding is None or binding.kind is not NameKind.ALIAS:
                return None
            return argument.this, binding.symbol
        else:
            return None

        symbol = None if identifier is None else self.lookup(identifier.name, scope)
        return None if symbol is None else (identifier, symbol)

    def _get_columns(self, scope: Scope, alias: str, node: exp.Expr, relation: exp.Expr | Scope) -> list[str] | None:
        """
        Read a relation's columns from the qualified copy of the statement.

        Example: for alias `t` in `SELECT t.a FROM t`, returns ["a"] when `t` has only column a.
        """
        if (resolver := self._get_resolver(scope)) is not None:
            source = resolver.scope.sources.get(alias)
            if isinstance(source, exp.Table) and not isinstance(source.this, exp.Identifier):
                names = source.alias_column_names
            elif alias == "":
                names = []
            else:
                names = list(resolver.get_source_columns(alias, only_visible=True))

            dialect = Dialect.get_or_raise(self.mapping.dialect)
            if dialect.EXCLUDES_PSEUDOCOLUMNS_FROM_STAR:
                names = [name for name in names if name.upper() not in dialect.PSEUDOCOLUMNS]
            if _is_usable(names):
                return names

        return [] if _is_known_empty(node, relation, self.mapping) else None

    def _get_resolver(self, scope: Scope) -> Resolver | None:
        """
        Get the Resolver over the qualified copy of a scope.

        Example: the resolver of `SELECT t.* FROM t` lists the columns of `t` after the star is expanded.
        """
        if not self._resolvers:
            self._qualify_copies()
        return self._resolvers.get(id(scope.expression))

    def _qualify_copies(self) -> None:
        """
        Copy, qualify and scope every root expression once, and record a Resolver for each original scope.

        Example: the roots of `UPDATE t SET a = 1 FROM u` are the statement and its row-scope probe.
        """
        self._resolvers = {}

        if _is_checking():
            self._snapshot_shape = _get_shape(self.statement)

        for root, originals in self._group_scopes_by_root():
            self._bind_root(root, originals)

    def _bind_root(self, root: exp.Expr, originals: list[Scope]) -> None:
        """
        Qualify a copy of `root` and give each original scope the Resolver of its qualified twin.

        A fresh copy is node-for-node identical to its original, so each original query expression is matched to
        its copy before qualification replaces nodes. Scopes that qualification adds, such as the one for
        `(t JOIN u USING (a)) j`, have no original and are ignored.

        Example: `SELECT j.* FROM (t JOIN u USING (a)) j` has one query scope; its copy has two, and the
        original is bound to the outer one.
        """
        copy = root.copy()
        twins = {id(original): twin for original, twin in zip(root.walk(), copy.walk())}

        try:
            self._qualify(copy)
        except sqlglot.errors.OptimizeError:
            # TODO: avoid try/catch if possible as it catches many errors
            # sqlglot rejects some DML shapes, such as `UPDATE .. FROM r JOIN o`, so their scopes stay unbound
            # and every lookup in them reports unknown columns.
            for original in originals:
                self._resolvers[id(original.expression)] = None
            return

        twin_scopes = {id(scope.expression): scope for scope in traverse_scope(copy)}
        for original in originals:
            twin = twin_scopes.get(id(twins[id(original.expression)]))
            if twin is not None:
                self._resolvers[id(original.expression)] = Resolver(twin, self.mapping)

    def _group_scopes_by_root(self) -> list[tuple[exp.Expr, list[Scope]]]:
        """
        Group the scopes by the root expression they belong to: the statement, or a synthetic row-scope probe.

        Example: `UPDATE ... FROM items p` adds a probe `SELECT FROM t JOIN items p` as its own root.
        """
        groups: dict[int, tuple[exp.Expr, list[Scope]]] = {}

        for scope in self.scopes.values():
            top = scope.expression

            while top.parent is not None and top is not self.statement:
                top = top.parent

            groups.setdefault(id(top), (top, []))[1].append(scope)

        return list(groups.values())

    def _qualify(self, root: exp.Expr) -> None:
        """
        Normalize, annotate and qualify a copy in place so its stars are expanded when the sources are known.

        Example:
            `SELECT t.* FROM t` becomes `SELECT t.a AS a, t.b AS b FROM t` when `t` has columns a and b.
        """
        dialect = self.mapping.dialect
        normalize_identifiers.normalize_identifiers(root, dialect=dialect)
        self.mapping.dialect_config.preserve_output_names(root)
        annotate_types(root, dialect=dialect, schema=self.mapping, overwrite_types=False)
        qualify_function_columns(root, self.mapping)
        qualifier.apply_qualify(root, dialect, self.mapping, validate_columns=False, allow_partial_qualification=True)


def _find_enclosing_definition(node: exp.Expr) -> exp.CTE | exp.Subquery | exp.Lateral | None:
    """
    Find the closest CTE, or derived table / lateral in table position, that a node is part of.
    Scalar subqueries are skipped.

    Example: for `x` in `FROM (SELECT (SELECT 1) AS x) AS q`, the definition is the derived table `q`, not the scalar subquery.
    """
    ancestor = node.parent

    while ancestor is not None:
        if isinstance(ancestor, exp.CTE):
            return ancestor

        if isinstance(ancestor, exp.Subquery) and isinstance(ancestor.parent, exp.Lateral):
            # The query wrapped by a LATERAL is the LATERAL's body, not a relation of its own
            ancestor = ancestor.parent
            continue

        if isinstance(ancestor, (exp.Subquery, exp.Lateral)) and ex.is_table_position(ancestor):
            return ancestor

        ancestor = ancestor.parent
    return None


def _get_join_sources(expression: exp.Expr) -> tuple[set[str], set[str]]:
    """
    Collect visible aliases and nullable aliases from a FROM join tree.

    Example: `a LEFT JOIN (b FULL JOIN c ON TRUE) ON FALSE` null-extends `b` and `c`.
    """
    aliases, nullable = set(), set()
    if isinstance(expression, exp.Select):
        if from_ := expression.args.get("from_"):
            aliases, nullable = _get_join_sources(from_.this)
    elif isinstance(expression, exp.Subquery) and not expression.alias:
        aliases, nullable = _get_join_sources(expression.this)
    elif alias := expression.alias_or_name:
        aliases.add(alias)

    left = aliases.copy()
    for join in expression.args.get("joins") or []:
        right, right_nullable = _get_join_sources(join.this)
        nullable.update(right_nullable)
        if join.side in ("RIGHT", "FULL"):
            nullable.update(left)
        if join.side in ("LEFT", "FULL"):
            nullable.update(right)
        aliases.update(right)
        if not (join.side or join.kind or join.method or join.args.get("on") or join.args.get("using")):
            left = right
        else:
            left.update(right)
    return aliases, nullable


def _is_checking() -> bool:
    """
    Check whether the stale-snapshot debug check is on.
    """
    return os.environ.get("SQLLEAF_CHECK_BINDER", "").strip().lower() in ("1", "true", "yes", "on")


def _get_shape(statement: exp.Expr) -> int:
    """
    Fingerprint what the relations of a statement expose: projection names, VALUES width, FROM sources and
    alias columns. Rewrites that keep this unchanged leave the binder's snapshot valid.

    Example: `SELECT s.name FROM s` and `SELECT name(s.*) FROM s` have the same shape.
    """
    shape = []
    for node in statement.walk():
        if isinstance(node, exp.Select):
            shape.append(("select", tuple(e.alias_or_name for e in node.expressions)))
        elif isinstance(node, exp.Values):
            shape.append(("values", tuple(len(t.expressions) for t in node.expressions)))
        elif isinstance(node, exp.Table):
            shape.append(("table", node.name, tuple(node.alias_column_names)))
        elif isinstance(node, (exp.Unnest, exp.Subquery, exp.Lateral)):
            shape.append((type(node).__name__, node.alias, tuple(node.alias_column_names)))
    return hash(tuple(shape))


def _is_usable(columns: list[str]) -> bool:
    """
    Check that column names are all known, named and unique so they can safely identify columns.

    Example: `["a", "b"]` is usable; `["a", "a"]`, `["*"]` and `["?column?"]` are not.
    """
    if not columns or len(columns) != len(set(columns)):
        return False
    return not {"", "*", "?column?"}.intersection(columns)


def _is_known_empty(node: exp.Expr, relation: exp.Expr | Scope, object_mapping: ObjectMapping) -> bool:
    """Check whether a FROM item is known to have no columns, as opposed to having unknown ones.

    Example:
        A table created with no column definitions is known empty; an unregistered table is not.
    """
    if isinstance(relation, exp.Table) and isinstance(relation.this, exp.Identifier):
        if node.alias_column_names:
            return False

        query = object_mapping.lookup_table_query(relation, raise_on_missing=False)
        if query is not None and not query.get_column_defs():
            return True

        return object_mapping.find_columns_for_table(relation, raise_on_missing=False) == {}

    return (
        isinstance(relation, Scope) and isinstance(relation.expression, exp.Select) and not relation.expression.selects
    )
