import os
import sys

from tests.new_fixtures import holder as holder

sys.path.append(os.path.join(os.path.dirname(__file__), "..", "..", ".."))

DIALECT = "postgres"


def test__on_conflict_set_multiple_columns_tuple(holder):
    sql = """
    INSERT INTO fruit.processed (name, kind)
    SELECT name, kind
    FROM fruit.raw
    ON CONFLICT (name)
    DO UPDATE SET (name, kind) = (EXCLUDED.name, EXCLUDED.kind);
    """
    h = holder(sql=sql, dialect=DIALECT, with_tables=True)

    transformed = "INSERT INTO fruit.processed (name, kind) SELECT raw.name AS name, raw.kind AS kind FROM fruit.raw AS raw"
    assert h.holders[0].transformed.statement.sql(dialect=DIALECT) == transformed
    assert h.holders[0].downstream_holders[0].transformed.statement.sql(dialect=DIALECT) == transformed
    assert h.paths == [
        ["column[fruit.raw.name]", "column[fruit.processed.name]"],
        ["column[fruit.raw.name]", "column[fruit.processed.name]"],
        ["column[fruit.raw.kind]", "column[fruit.processed.kind]"],
        ["column[fruit.raw.kind]", "column[fruit.processed.kind]"],
    ]
    assert len(h.nodes) == 4
    assert len(h.edges) == 4


def test__on_conflict_union_source(holder):
    sql = """
    CREATE TABLE public.t (id int primary key, name text, note text default 'dflt');
    CREATE TABLE public.s (id int, name text, note text);
    CREATE TABLE public.r (id int, name text, note text);
    INSERT INTO public.t (id, name) SELECT id, name FROM public.s UNION ALL SELECT id, name FROM public.r ON CONFLICT (id) DO UPDATE SET name = EXCLUDED.name;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.holders[-1].downstream_holders[0].transformed.statement.sql(dialect=DIALECT) == (
        'INSERT INTO public.t (name) SELECT excluded.name AS name FROM (SELECT s.name AS name FROM public.s AS s UNION ALL SELECT r.name AS name FROM public.r AS r) AS excluded'
    )
    assert h.paths == [
        ['column[public.s.id]', 'column[public.t.id]'],
        ['column[public.r.id]', 'column[public.t.id]'],
        ['column[public.s.name]', 'column[excluded.name]', 'column[public.t.name]'],
        ['column[public.s.name]', 'column[public.t.name]'],
        ['column[public.r.name]', 'column[excluded.name]', 'column[public.t.name]'],
        ['column[public.r.name]', 'column[public.t.name]'],
        ['literal["dflt"]', 'column[public.t.note]'],
        ['literal["dflt"]', 'column[public.t.note]'],
    ]
    assert len(h.nodes) == 10
    assert len(h.edges) == 9


def test__on_conflict_parenthesised_source(holder):
    sql = """
    CREATE TABLE public.t (id int primary key, name text, note text default 'dflt');
    CREATE TABLE public.s (id int, name text, note text);
    CREATE TABLE public.r (id int, name text, note text);
    INSERT INTO public.t (id, name) (SELECT id, name FROM public.s) ON CONFLICT (id) DO UPDATE SET name = EXCLUDED.name;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.holders[-1].downstream_holders[0].transformed.statement.sql(dialect=DIALECT) == (
        'INSERT INTO public.t (name) SELECT s.name AS name FROM public.s AS s'
    )
    assert h.paths == [
        ['column[public.s.id]', 'column[public.t.id]'],
        ['column[public.s.name]', 'column[public.t.name]'],
        ['column[public.s.name]', 'column[public.t.name]'],
        ['literal["dflt"]', 'column[public.t.note]'],
        ['literal["dflt"]', 'column[public.t.note]'],
    ]
    assert len(h.nodes) == 7
    assert len(h.edges) == 5


def test__on_conflict_default_values_source(holder):
    sql = """
    CREATE TABLE public.t (id int primary key, name text, note text default 'dflt');
    CREATE TABLE public.s (id int, name text, note text);
    CREATE TABLE public.r (id int, name text, note text);
    INSERT INTO public.t DEFAULT VALUES ON CONFLICT (id) DO UPDATE SET name = 'x';
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.holders[-1].downstream_holders[0].transformed.statement.sql(dialect=DIALECT) == (
        "INSERT INTO public.t (name) SELECT 'x' AS name FROM (SELECT 1 AS _) AS excluded"
    )
    assert h.paths == [
        ['null[NULL]', 'column[public.t.id]'],
        ['null[NULL]', 'column[public.t.name]'],
        ['literal["dflt"]', 'column[public.t.note]'],
        ['literal["x"]', 'column[public.t.name]'],
        ['literal["dflt"]', 'column[public.t.note]'],
    ]
    assert len(h.nodes) == 8
    assert len(h.edges) == 5


def test__on_conflict_star_source(holder):
    sql = """
    CREATE TABLE public.t (id int primary key, name text, note text default 'dflt');
    CREATE TABLE public.s (id int, name text, note text);
    CREATE TABLE public.r (id int, name text, note text);
    INSERT INTO public.t SELECT * FROM public.s ON CONFLICT (id) DO UPDATE SET note = EXCLUDED.note;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.holders[-1].downstream_holders[0].transformed.statement.sql(dialect=DIALECT) == (
        'INSERT INTO public.t (note) SELECT s.note AS note FROM public.s AS s'
    )
    assert h.paths == [
        ['column[public.s.id]', 'column[public.t.id]'],
        ['column[public.s.name]', 'column[public.t.name]'],
        ['column[public.s.note]', 'column[public.t.note]'],
        ['column[public.s.note]', 'column[public.t.note]'],
    ]
    assert len(h.nodes) == 6
    assert len(h.edges) == 4


def test__on_conflict_values_fewer_than_columns(holder):
    sql = """
    CREATE TABLE public.t (id int primary key, name text, note text default 'dflt');
    CREATE TABLE public.s (id int, name text, note text);
    CREATE TABLE public.r (id int, name text, note text);
    INSERT INTO public.t VALUES (1, 'a') ON CONFLICT (id) DO UPDATE SET note = EXCLUDED.note;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.holders[-1].downstream_holders[0].transformed.statement.sql(dialect=DIALECT) == (
        "INSERT INTO public.t (note) SELECT 'dflt' AS note FROM (SELECT 1 AS _) AS excluded"
    )
    assert h.paths == [
        ['literal[1]', 'column[public.t.id]'],
        ['literal["a"]', 'column[public.t.name]'],
        ['literal["dflt"]', 'column[public.t.note]'],
        ['literal["dflt"]', 'column[public.t.note]'],
    ]
    assert len(h.nodes) == 7
    assert len(h.edges) == 4


def test__on_conflict_source_with_inner_cte(holder):
    sql = """
    CREATE TABLE public.t (id int primary key, name text, note text default 'dflt');
    CREATE TABLE public.s (id int, name text, note text);
    CREATE TABLE public.r (id int, name text, note text);
    INSERT INTO public.t (id, name) WITH c AS (SELECT id, name FROM public.s) SELECT id, name FROM c ON CONFLICT (id) DO UPDATE SET name = EXCLUDED.name;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.holders[-1].downstream_holders[0].transformed.statement.sql(dialect=DIALECT) == (
        'INSERT INTO public.t (name) SELECT excluded.name AS name FROM (WITH c AS (SELECT s.name AS name FROM public.s AS s) SELECT c.name AS name FROM c AS c) AS excluded'
    )
    assert h.paths == [
        ['column[public.s.id]', 'column[c.id]', 'column[public.t.id]'],
        ['column[public.s.name]', 'column[c.name]', 'column[excluded.name]', 'column[public.t.name]'],
        ['column[public.s.name]', 'column[c.name]', 'column[public.t.name]'],
        ['literal["dflt"]', 'column[public.t.note]'],
        ['literal["dflt"]', 'column[public.t.note]'],
    ]
    assert len(h.nodes) == 11
    assert len(h.edges) == 9


def test__on_conflict_excluded_column_set_to_default(holder):
    sql = """
    CREATE TABLE public.t (id int primary key, name text, note text default 'dflt');
    CREATE TABLE public.s (id int, name text, note text);
    CREATE TABLE public.r (id int, name text, note text);
    INSERT INTO public.t (id, note) VALUES (1, DEFAULT) ON CONFLICT (id) DO UPDATE SET name = EXCLUDED.note;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.holders[-1].downstream_holders[0].transformed.statement.sql(dialect=DIALECT) == (
        "INSERT INTO public.t (name) SELECT excluded.note AS name FROM (SELECT 'dflt' AS note) AS excluded"
    )
    assert h.paths == [
        ['literal[1]', 'column[public.t.id]'],
        ['literal["dflt"]', 'column[public.t.note]'],
        ['literal["dflt"]', 'column[excluded.note]', 'column[public.t.name]'],
        ['literal["dflt"]', 'column[public.t.note]'],
    ]
    assert len(h.nodes) == 8
    assert len(h.edges) == 5
