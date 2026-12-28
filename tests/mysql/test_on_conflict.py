import os
import sys

from tests.new_fixtures import holder as holder

sys.path.append(os.path.join(os.path.dirname(__file__), "..", "..", ".."))

DIALECT = "mysql"


def test__on_duplicate_key_union_source(holder):
    sql = """
    CREATE TABLE t (id int primary key, name varchar(20), note varchar(20));
    CREATE TABLE s (id int, name varchar(20), note varchar(20));
    CREATE TABLE r (id int, name varchar(20), note varchar(20));
    INSERT INTO t (id, name) SELECT id, name FROM s UNION ALL SELECT id, name FROM r ON DUPLICATE KEY UPDATE name = VALUES(name);
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.holders[-1].downstream_holders[0].transformed.statement.sql(dialect=DIALECT) == (
        'INSERT INTO t (name) SELECT excluded.name AS name FROM (SELECT s.name AS name FROM s AS s UNION ALL SELECT r.name AS name FROM r AS r) AS excluded'
    )
    assert h.paths == [
        ['column[s.id]', 'column[t.id]'],
        ['column[r.id]', 'column[t.id]'],
        ['column[s.name]', 'column[excluded.name]', 'column[t.name]'],
        ['column[s.name]', 'column[t.name]'],
        ['column[r.name]', 'column[excluded.name]', 'column[t.name]'],
        ['column[r.name]', 'column[t.name]'],
    ]
    assert len(h.nodes) == 7
    assert len(h.edges) == 7


def test__on_duplicate_key_star_source(holder):
    sql = """
    CREATE TABLE t (id int primary key, name varchar(20), note varchar(20));
    CREATE TABLE s (id int, name varchar(20), note varchar(20));
    CREATE TABLE r (id int, name varchar(20), note varchar(20));
    INSERT INTO t SELECT * FROM s ON DUPLICATE KEY UPDATE note = VALUES(note);
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.holders[-1].downstream_holders[0].transformed.statement.sql(dialect=DIALECT) == (
        'INSERT INTO t (note) SELECT s.note AS note FROM s AS s'
    )
    assert h.paths == [
        ['column[s.id]', 'column[t.id]'],
        ['column[s.name]', 'column[t.name]'],
        ['column[s.note]', 'column[t.note]'],
        ['column[s.note]', 'column[t.note]'],
    ]
    assert len(h.nodes) == 6
    assert len(h.edges) == 4


def test__on_duplicate_key_row_alias_with_column_list(holder):
    sql = """
    CREATE TABLE t (id int primary key, name varchar(20), note varchar(20));
    CREATE TABLE s (id int, name varchar(20), note varchar(20));
    CREATE TABLE r (id int, name varchar(20), note varchar(20));
    INSERT INTO t (id, name) VALUES (1, 'a') AS nw(i, n) ON DUPLICATE KEY UPDATE name = nw.n;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.holders[-1].downstream_holders[0].transformed.statement.sql(dialect=DIALECT) == (
        "INSERT INTO t (name) SELECT nw.n AS name FROM (SELECT 'a' AS n) AS nw"
    )
    assert h.paths == [
        ['literal[1]', 'column[t.id]'],
        ['literal["a"]', 'column[t.name]'],
        ['literal["a"]', 'column[nw.n]', 'column[t.name]'],
    ]
    assert len(h.nodes) == 6
    assert len(h.edges) == 4
