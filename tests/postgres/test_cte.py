import os
import sys

from tests.new_fixtures import holder as holder

sys.path.append(os.path.join(os.path.dirname(__file__), "..", "..", ".."))

import pytest
import sqlglot

from sqlleaf.exception import SqlLeafException
from sqlleaf.models.query import DeleteQuery, InsertQuery, MergeQuery, SelectQuery, UpdateQuery

DIALECT = "postgres"


def test__cte_nested(holder):
    sql = """
    WITH outer_cte AS (
        WITH inner_cte AS (
            SELECT name FROM fruit.raw
        )
        SELECT * FROM inner_cte
    )
    INSERT INTO fruit.processed
    SELECT * FROM outer_cte;
    """
    h = holder(sql=sql, dialect=DIALECT, with_tables=True)

    assert h.paths == [
        ["column[fruit.raw.name]", "column[inner_cte.name]", "column[outer_cte.name]", "column[fruit.processed.name]"]
    ]
    assert len(h.nodes) == 4
    assert len(h.edges) == 3


def test__cte_reference_with_alias_column_list_keeps_cte_column(holder):
    sql = """
    CREATE TABLE users(first_name text, last_name text);
    CREATE TABLE target(first_name text, last_name text);

    INSERT INTO public.target (first_name)
    WITH c AS (SELECT first_name FROM users)
    SELECT y FROM c AS c2(y);
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.holders[-1].transformed.statement.sql(dialect=DIALECT) == (
        "INSERT INTO public.target (first_name) "
        "WITH c AS (SELECT users.first_name AS first_name FROM public.users AS users) "
        "SELECT c2.y AS first_name FROM c AS c2(y)"
    )

    assert h.paths == [
        [
            "column[public.users.first_name]",
            "column[c.first_name]",
            "column[c2.y]",
            "column[public.target.first_name]",
        ]
    ]


def test__cte_update_returning_with_old_and_new_aliases(holder):
    sql = """
    WITH first_cte AS (
        UPDATE fruit.raw
        SET name = 'pear'
        RETURNING old.age as age, new.age as new_age
    )
    UPDATE fruit.processed
    SET age = first_cte.age
    FROM first_cte;
    """
    h = holder(sql=sql, dialect=DIALECT, with_tables=True)

    assert h.paths == [
        ["column[fruit.raw.age]", "column[first_cte.age]", "column[fruit.processed.age]"],
        ['literal["pear"]', "column[fruit.raw.name]"],
    ]
    assert [UpdateQuery] == h.query_types
    assert [UpdateQuery] == list(map(type, [ch.original for ch in h.holders[0].downstream_holders]))
    assert len(h.nodes) == 5
    assert len(h.edges) == 3


def test__cte_fails_for_returning_unaliased_function(holder):
    with pytest.raises(SqlLeafException) as e:
        sql = """
        WITH first_cte AS (
            UPDATE fruit.raw
            SET name = 'pear'
            RETURNING upper(name)
        )
        INSERT INTO fruit.processed
        SELECT name
        FROM first_cte;
        """
        holder(sql=sql, dialect=DIALECT, with_tables=True)

    assert (
        e.value.args[0]
        == "Non-column expression (UPPER(name)) must have an alias inside RETURNING to prevent ambiguity."
    )


def test__cte_fails_for_returning_ambiguous_aliases(holder):
    with pytest.raises(SqlLeafException) as e:
        sql = """
        WITH first_cte AS (
            UPDATE fruit.raw
            SET name = 'pear'
            RETURNING old.name, new.name
        )
        INSERT INTO fruit.processed
        SELECT name
        FROM first_cte;
        """
        holder(sql=sql, dialect=DIALECT, with_tables=True)

    assert e.value.args[0] == "Column reference 'first_cte.name' is ambiguous (2 possible options)"


def test__select_complex_array_min(holder):
    sql = """
    CREATE TABLE target(age INT);

    INSERT INTO public.target (age)
    WITH data_source AS (
        SELECT CAST(ARRAY[10, -1, 5, 4.4] AS DECIMAL[]) AS my_array
    )
    SELECT (
        SELECT MIN(data_source.my_array[g.i]) AS min
        FROM GENERATE_SUBSCRIPTS(my_array, 1) AS g(i)
    )
    FROM data_source AS data_source;
    """
    holder(sql=sql, dialect=DIALECT)


def test__cte_two_updates_inside_update(holder):
    sql = """
    WITH first_cte AS (
        UPDATE fruit.raw
        SET name = 'pear'
        RETURNING age, old.age as old_age, new.age as new_age
    ),
    second_cte AS (
        UPDATE fruit.raw AS r
        SET name = 'tomato'
        RETURNING *, OLD.*, NEW.*
    )
    UPDATE fruit.processed
    SET age = first_cte.age
    FROM first_cte;
    """
    h = holder(sql=sql, dialect=DIALECT, with_tables=True)
    h.lineage.print_tree()
    h.lineage.print_json()

    assert h.paths == [
        ["column[fruit.raw.age]", "column[first_cte.age]", "column[fruit.processed.age]"],
        ['literal["pear"]', "column[fruit.raw.name]"],
        ['literal["tomato"]', "column[fruit.raw.name]"],
    ]
    assert [UpdateQuery] == h.query_types
    assert [UpdateQuery, UpdateQuery] == list(map(type, [ch.original for ch in h.holders[0].downstream_holders]))
    assert len(h.nodes) == 6
    assert len(h.edges) == 4


def test__cte_delete_inside_insert(holder):
    sql = """
    WITH cte AS (
        DELETE FROM fruit.raw
        RETURNING *
    )
    INSERT INTO fruit.processed (name)
    SELECT name
    FROM cte;
    """
    h = holder(sql=sql, dialect=DIALECT, with_tables=True)

    assert h.paths == [
        ["column[fruit.raw.name]", "column[cte.name]", "column[fruit.processed.name]"],
    ]
    assert [InsertQuery] == h.query_types
    assert [DeleteQuery] == list(map(type, [ch.original for ch in h.holders[0].downstream_holders]))
    assert len(h.nodes) == 3
    assert len(h.edges) == 2


def test__cte_insert_inside_delete(holder):
    sql = """
    WITH cte AS (
        INSERT INTO fruit.raw (name)
        SELECT 'hello' AS name
        RETURNING *
    )
    DELETE FROM fruit.processed p
    USING cte AS c
    WHERE p.name = c.name
    """
    h = holder(sql=sql, dialect=DIALECT, with_tables=True)

    assert h.paths == [
        ['literal["hello"]', "column[fruit.raw.name]"],
    ]
    assert [DeleteQuery] == h.query_types
    assert [InsertQuery] == list(map(type, [ch.original for ch in h.holders[0].downstream_holders]))
    assert len(h.nodes) == 2
    assert len(h.edges) == 1


def test__cte_delete_inside_delete(holder):
    sql = """
    WITH cte AS (
        DELETE FROM fruit.raw
        RETURNING *
    )
    DELETE FROM fruit.processed p
    USING cte AS c
    WHERE p.name = c.name
    """
    h = holder(sql=sql, dialect=DIALECT, with_tables=True)

    assert h.paths == []
    assert [DeleteQuery] == h.query_types
    assert [DeleteQuery] == list(map(type, [ch.original for ch in h.holders[0].downstream_holders]))
    assert len(h.nodes) == 0
    assert len(h.edges) == 0


def test__cte_merge_inside_select(holder):
    sql = """
    WITH cte AS (
        MERGE INTO fruit.processed AS t
        USING fruit.raw AS s
        ON t.kind = s.kind
        WHEN MATCHED THEN
            UPDATE SET name = s.name
        WHEN NOT MATCHED THEN
            INSERT (label) VALUES (s.kind)
        RETURNING merge_action() as action, t.*
    )
    SELECT 1;
    """
    h = holder(sql=sql, dialect=DIALECT, with_tables=True)

    assert h.paths == [
        ["column[fruit.raw.name]", "column[fruit.processed.name]"],
        ["column[fruit.raw.kind]", "column[fruit.processed.label]"],
    ]
    assert [SelectQuery] == h.query_types
    assert [MergeQuery] == list(map(type, [ch.original for ch in h.holders[0].downstream_holders]))
    assert [UpdateQuery, InsertQuery] == list(
        map(type, [ch.original for ch in h.holders[0].downstream_holders[0].downstream_holders])
    )
    assert len(h.nodes) == 4
    assert len(h.edges) == 2


def test__cte_merge_inside_insert(holder):
    sql = """
    CREATE TABLE public.fruit (name VARCHAR, kind VARCHAR);
    CREATE TABLE public.drink (name2 VARCHAR, kind2 VARCHAR);
    CREATE TABLE public.fruit_drink (action VARCHAR, name VARCHAR, kind VARCHAR, name2 VARCHAR, kind2 VARCHAR);

    WITH cte AS (
        MERGE INTO public.fruit AS t
        USING public.drink AS s
        ON t.name = s.name2
        WHEN MATCHED THEN
            UPDATE SET name = s.name2
        WHEN NOT MATCHED THEN
            INSERT (kind) VALUES (s.kind2)
        RETURNING merge_action() as action, *
    )
    INSERT INTO public.fruit_drink
    SELECT *
    FROM cte;
    """
    h = holder(sql=sql, dialect=DIALECT, with_tables=False)

    assert h.paths == [
        ["function[MERGE_ACTION]", "column[cte.action]", "column[public.fruit_drink.action]"],
        [
            "column[public.drink.name2]",
            "column[public.fruit.name]",
            "column[cte.name]",
            "column[public.fruit_drink.name]",
        ],
        ["column[public.drink.name2]", "column[cte.name2]", "column[public.fruit_drink.name2]"],
        [
            "column[public.drink.kind2]",
            "column[public.fruit.kind]",
            "column[cte.kind]",
            "column[public.fruit_drink.kind]",
        ],
        ["column[public.drink.kind2]", "column[cte.kind2]", "column[public.fruit_drink.kind2]"],
    ]
    assert (
        h.holders[3].transformed.statement.sql(dialect=DIALECT) == "WITH cte AS ("
        "SELECT MERGE_ACTION() AS action, t.name AS name, t.kind AS kind, s.name2 AS name2, "
        "s.kind2 AS kind2 FROM public.fruit AS t JOIN public.drink AS s ON t.name = s.name2) "
        "INSERT INTO public.fruit_drink (action, name, kind, name2, kind2) "
        "SELECT cte.action AS action, cte.name AS name, cte.kind AS kind, cte.name2 AS name2, cte.kind2 AS kind2 "
        "FROM cte AS cte"
    )
    assert len(h.nodes) == 15
    assert len(h.edges) == 12


def test__cte_merge_with_update_and_insert(holder):
    sql = """
    WITH merge_cte AS (
        SELECT kind, name
        FROM fruit.raw
    )
    MERGE INTO fruit.processed AS t
    USING merge_cte AS s
    ON t.kind = s.kind
    WHEN MATCHED THEN
        UPDATE SET name = s.name
    WHEN NOT MATCHED THEN
        INSERT (label) VALUES (s.kind);
    """
    h = holder(sql=sql, dialect=DIALECT, with_tables=True)

    assert h.paths == [
        ["column[fruit.raw.name]", "column[merge_cte.name]", "column[fruit.processed.name]"],
        ["column[fruit.raw.kind]", "column[merge_cte.kind]", "column[fruit.processed.label]"],
    ]
    assert len(h.nodes) == 6
    assert len(h.queries_original) == 1
    assert [UpdateQuery, InsertQuery] == list(map(type, [ch.original for ch in h.holders[0].downstream_holders]))


def test__cte_insert_inside_insert(holder):
    sql = """
    WITH insert_cte AS (
        INSERT INTO fruit.raw as r (name)
        SELECT 'orange' as name
        RETURNING name, kind
    )
    INSERT INTO fruit.processed (name, kind)
    SELECT name, kind FROM insert_cte;
    """
    h = holder(sql=sql, dialect=DIALECT, with_tables=True)

    assert h.paths == [
        ["column[fruit.raw.kind]", "column[insert_cte.kind]", "column[fruit.processed.kind]"],
        ['literal["orange"]', "column[fruit.raw.name]", "column[insert_cte.name]", "column[fruit.processed.name]"],
    ]
    assert [InsertQuery] == h.query_types
    assert [InsertQuery] == list(map(type, [ch.original for ch in h.holders[0].downstream_holders]))
    assert len(h.nodes) == 7
    assert len(h.edges) == 5


def test__cte_insert_inside_insert_conflict_returning(holder):
    sql = """
    WITH insert_cte AS (
        INSERT INTO fruit.raw (name)
        VALUES ('pear')
        ON CONFLICT (name)
        DO UPDATE SET
            name = LOWER(EXCLUDED.name)
        RETURNING name, 'pear' as kind
    )
    INSERT INTO fruit.processed (name, kind, label)
    SELECT name, kind, 'pear' as label FROM insert_cte;
    """
    h = holder(sql=sql, dialect=DIALECT, with_tables=True)

    assert h.paths == [
        ['literal["pear"]', "column[insert_cte.kind]", "column[fruit.processed.kind]"],
        ['literal["pear"]', "column[fruit.processed.label]"],
        ['literal["pear"]', "column[fruit.raw.name]", "column[insert_cte.name]", "column[fruit.processed.name]"],
        [
            'literal["pear"]',
            "column[excluded.name]",
            "function[LOWER]",
            "column[fruit.raw.name]",
            "column[insert_cte.name]",
            "column[fruit.processed.name]",
        ],
    ]
    assert len(h.nodes) == 12
    assert len(h.edges) == 9


def test__cte_insert_and_update_inside_select(holder):
    sql = """
    WITH insert_cte AS (
        INSERT INTO fruit.raw (name)
        SELECT 'orange' as name
        RETURNING fruit.raw.name, name, *
    ),
    update_cte AS (
        UPDATE fruit.raw AS r
        SET name = 'banana'
    )
    SELECT 1;
    """
    h = holder(sql=sql, dialect=DIALECT, with_tables=True)

    assert h.paths == [['literal["orange"]', "column[fruit.raw.name]"], ['literal["banana"]', "column[fruit.raw.name]"]]
    assert [SelectQuery] == h.query_types
    assert [InsertQuery, UpdateQuery] == list(map(type, [ch.original for ch in h.holders[0].downstream_holders]))
    assert len(h.nodes) == 3
    assert len(h.edges) == 2


#
# # TODO: requires new algorithm
# def test__cte_recursive_view(holder):
#     sql = """
#     WITH RECURSIVE numbers AS (
#         SELECT 1 AS n
#         UNION ALL
#         SELECT n + 1 AS n
#         FROM numbers
#         WHERE n < 5
#     )
#     INSERT INTO fruit.processed (age)
#     SELECT n AS age FROM numbers;
#     """
#     h = holder(sql=sql, dialect=DIALECT, with_tables=True)
#
#     assert h.paths == [
#         [
#             "literal[1 type=INT query_depth=1 statement=0 select=0]",
#             "column[numbers.n type=INT kind=cte member=anchor statement=0]",
#             "column[fruit.processed.age type=INT ]",
#         ],
#         [
#             "literal[1 type=INT query_depth=1 statement=0 select=0]",
#             "column[numbers.n type=INT kind=cte member=anchor statement=0]",
#             "function[ADD type=INT query_depth=1 statement=0 select=0]",
#             "column[numbers.n type=INT kind=cte member=recursive statement=0]",
#             "column[fruit.processed.age type=INT ]",
#         ],
#         [
#             "literal[1 type=INT query_depth=1 statement=0 select=0 func_depth=1 func_arg=1]",
#             "function[ADD type=INT query_depth=1 statement=0 select=0]",
#             "column[numbers.n type=INT kind=cte member=recursive statement=0]",
#             "column[fruit.processed.age type=INT ]",
#         ],
#     ]

# TODO
# Recursive CTE with multiple anchor members — e.g. SELECT 1 UNION ALL SELECT 2 UNION ALL SELECT n+1 FROM cte
# Recursive CTE referencing itself multiple times — SELECT a.n + b.n FROM cte a, cte b
# CTE used in multiple places — WITH cte AS (...) INSERT INTO x SELECT FROM cte JOIN cte
# CTE with UNION inside — a CTE whose body is a UNION (not recursive)


def test__cte_materialized(holder):
    sql = """
    WITH cte AS MATERIALIZED (
        SELECT 1 AS n
    )
    INSERT INTO fruit.processed (age)
    SELECT n AS age FROM cte;
    """
    h = holder(sql=sql, dialect=DIALECT, with_tables=True)

    assert h.paths == [["literal[1]", "column[cte.n]", "column[fruit.processed.age]"]]
    assert h.nodes_full == [
        "literal[name=1 type=INT position=[query_depth=1 query_width=0 statement=0 select=0]]",
        "column[name=n type=INT properties=[kind=cte subkind=materialized table=cte] position=[statement=0]]",
        "column[name=age type=INT properties=[kind=table table=processed schema=fruit]]",
    ]
    assert len(h.nodes) == 3
    assert len(h.edges) == 2


def test__cte_simple(holder):
    sql = """
    WITH cte_names AS (
        SELECT
            lower(age) as age,
            'hello' as name
        FROM fruit.raw r
    )
    INSERT INTO fruit.processed (name, age)
    SELECT
        name,
        age
    FROM cte_names;
    """
    h = holder(sql=sql, dialect=DIALECT, with_tables=True)

    assert h.paths == [
        ['literal["hello"]', "column[cte_names.name]", "column[fruit.processed.name]"],
        ["column[fruit.raw.age]", "function[LOWER]", "column[cte_names.age]", "column[fruit.processed.age]"],
    ]
    assert len(h.nodes) == 7
    assert len(h.edges) == 5


def test__cte_with_values(holder):
    sql = """
    WITH cte (age, name) AS (
        VALUES (1, 'apple'), (2, 'banana')
    )
    INSERT INTO fruit.processed (age, name)
    SELECT * FROM cte;
    """
    h = holder(sql=sql, dialect=DIALECT, with_tables=True)
    expected = "WITH cte(age, name) AS (SELECT 1 AS age, 'apple' AS name UNION ALL SELECT 2 AS age, 'banana' AS name) INSERT INTO fruit.processed (age, name) SELECT cte.age AS age, cte.name AS name FROM cte AS cte"
    assert h.holders[0].transformed.statement.sql(dialect=DIALECT) == expected
    assert h.paths == [
        ['literal["apple"]', "column[cte.name]", "column[fruit.processed.name]"],
        ['literal["banana"]', "column[cte.name]", "column[fruit.processed.name]"],
        ["literal[1]", "column[cte.age]", "column[fruit.processed.age]"],
        ["literal[2]", "column[cte.age]", "column[fruit.processed.age]"],
    ]
    assert len(h.nodes) == 8
    assert len(h.edges) == 6


def test__cte_body_selects_from_values(holder):
    sql = """
    WITH cte AS (
        SELECT v.age, v.name FROM (VALUES (1, 'apple'), (2, 'banana')) v(age, name)
    )
    INSERT INTO fruit.processed (age, name)
    SELECT age, name FROM cte;
    """
    h = holder(sql=sql, dialect=DIALECT, with_tables=True)
    assert h.paths == [
        ['literal["apple"]', "column[v.name]", "column[cte.name]", "column[fruit.processed.name]"],
        ['literal["banana"]', "column[v.name]", "column[cte.name]", "column[fruit.processed.name]"],
        ["literal[1]", "column[v.age]", "column[cte.age]", "column[fruit.processed.age]"],
        ["literal[2]", "column[v.age]", "column[cte.age]", "column[fruit.processed.age]"],
    ]
    assert len(h.nodes) == 10
    assert len(h.edges) == 8


def test__cte_with_union(holder):
    sql = """
    WITH cte (age, name) AS (
        SELECT 1 AS age, 'apple' AS name
        UNION
        SELECT 2 AS age, 'banana' AS name
    )
    INSERT INTO fruit.processed (age, name)
    SELECT * FROM cte;
    """
    h = holder(sql=sql, dialect=DIALECT, with_tables=True)
    expected = "WITH cte(age, name) AS (SELECT 1 AS age, 'apple' AS name UNION SELECT 2 AS age, 'banana' AS name) INSERT INTO fruit.processed (age, name) SELECT cte.age AS age, cte.name AS name FROM cte AS cte"
    assert h.holders[0].transformed.statement.sql(dialect=DIALECT) == expected

    assert h.paths == [
        ['literal["apple"]', "column[cte.name]", "column[fruit.processed.name]"],
        ['literal["banana"]', "column[cte.name]", "column[fruit.processed.name]"],
        ["literal[1]", "column[cte.age]", "column[fruit.processed.age]"],
        ["literal[2]", "column[cte.age]", "column[fruit.processed.age]"],
    ]
    assert len(h.nodes) == 8
    assert len(h.edges) == 6


def test__cte_inside_select(holder):
    sql = """
    CREATE TABLE target(age INT);
    INSERT INTO target (age) SELECT (
        WITH cte AS (
            SELECT 'Hello Alice' AS msg
        )
        SELECT msg FROM cte
    ) AS age;
    """
    h = holder(sql=sql, dialect=DIALECT, with_tables=True)
    assert h.paths == [['literal["Hello Alice"]', "column[cte.msg]", "column[public.target.age]"]]
    assert len(h.nodes) == 3
    assert len(h.edges) == 2


def test__cte_named_columns(holder):
    sql = """
    WITH cte_names(col2, col1) AS (
        SELECT
            lower(age) as age,
            'hello' as name
        FROM fruit.raw r
    )
    INSERT INTO fruit.processed (name, age)
    SELECT
        col1,
        col2
    FROM cte_names;
    """
    h = holder(sql=sql, dialect=DIALECT, with_tables=True)

    assert h.paths == [
        ['literal["hello"]', "column[cte_names.col1]", "column[fruit.processed.name]"],
        ["column[fruit.raw.age]", "function[LOWER]", "column[cte_names.col2]", "column[fruit.processed.age]"],
    ]
    assert len(h.nodes) == 7
    assert len(h.edges) == 5


def test__cte_duplicate_columns(holder):
    sql = """
    WITH cte_names AS (
        SELECT 1 as number
    )
    INSERT INTO fruit.processed (age)
    SELECT c.number + c.number AS age
    FROM cte_names c;
    """
    h = holder(sql=sql, dialect=DIALECT, with_tables=True)

    assert h.paths == [
        ["literal[1]", "column[cte_names.number]", "function[ADD]", "column[fruit.processed.age]"],
        ["literal[1]", "column[cte_names.number]", "function[ADD]", "column[fruit.processed.age]"],
    ]
    assert h.nodes_full == [
        "literal[name=1 type=INT position=[query_depth=1 query_width=0 statement=0 select=0]]",
        "function[name=ADD type=INT position=[query_depth=0 query_width=0 statement=0 select=0]]",
        "column[name=number type=INT properties=[kind=cte table=cte_names] position=[statement=0]]",
        "column[name=age type=INT properties=[kind=table table=processed schema=fruit]]",
    ]
    assert len(h.edges) == 4


def test__cte_join_same_names(holder):
    sql = """
    CREATE TABLE fruit.old (kind VARCHAR);

    WITH cte_names AS (
        SELECT
            LOWER(r.kind || o.kind) as kind
        FROM fruit.raw r
        INNER JOIN fruit.old o
        ON r.kind = o.kind
    )
    INSERT INTO fruit.processed (kind)
    SELECT
        kind
    FROM cte_names;
    """
    h = holder(sql=sql, dialect=DIALECT, with_tables=True)

    assert h.paths == [
        [
            "column[fruit.raw.kind]",
            "function[DPIPE]",
            "function[LOWER]",
            "column[cte_names.kind]",
            "column[fruit.processed.kind]",
        ],
        [
            "column[fruit.old.kind]",
            "function[DPIPE]",
            "function[LOWER]",
            "column[cte_names.kind]",
            "column[fruit.processed.kind]",
        ],
    ]
    assert len(h.nodes) == 6
    assert len(h.edges) == 5


def test__cte_same_functions_different_levels(holder):
    sql = """
    WITH cte_names AS (
        SELECT
            'hello' as not_used,
            'a' as a_name,
            LOWER('a') as a_name1,
            1 as ignored
    )
    INSERT INTO fruit.processed (name, name1, name2, name3)
    SELECT
        'a' as name,
        LOWER('a') as name1,
        LOWER(cte_names.a_name) as name2,
        LOWER(LOWER(cte_names.a_name1)) as name3
    FROM cte_names;
    """
    h = holder(sql=sql, dialect=DIALECT, with_tables=True)

    assert h.paths == [
        ['literal["a"]', "column[fruit.processed.name]"],
        ['literal["a"]', "function[LOWER]", "column[fruit.processed.name1]"],
        ['literal["a"]', "column[cte_names.a_name]", "function[LOWER]", "column[fruit.processed.name2]"],
        [
            'literal["a"]',
            "function[LOWER]",
            "column[cte_names.a_name1]",
            "function[LOWER]",
            "function[LOWER]",
            "column[fruit.processed.name3]",
        ],
    ]
    assert len(h.nodes) == 15
    assert len(h.edges) == 11


def test__cte_two_identical(holder):
    sql = """
    WITH cte1 AS (SELECT 'a' as name)
    INSERT INTO fruit.processed
    SELECT c.name as name
    FROM cte1 c;

    WITH cte1 AS (SELECT 'a' as name)
    INSERT INTO fruit.processed
    SELECT c.name as name
    FROM cte1 c;
    """
    h = holder(sql=sql, dialect=DIALECT, with_tables=True)

    assert h.paths == [
        ['literal["a"]', "column[cte1.name]", "column[fruit.processed.name]"],
        ['literal["a"]', "column[cte1.name]", "column[fruit.processed.name]"],
    ]
    assert [InsertQuery, InsertQuery] == h.query_types
    assert len(h.nodes) == 5
    assert len(h.edges) == 4


def test__cte_two_same_name_different_query(holder):
    sql = """
    WITH cte1 AS (SELECT 1 as name)
    INSERT INTO fruit.processed
    SELECT c.name as name
    FROM cte1 c;

    WITH cte1 AS (SELECT 2 as name)
    INSERT INTO fruit.raw
    SELECT c.name as name
    FROM cte1 c;
    """
    h = holder(sql=sql, dialect=DIALECT, with_tables=True)

    assert h.paths == [
        ["literal[1]", "column[cte1.name]", "column[fruit.processed.name]"],
        ["literal[2]", "column[cte1.name]", "column[fruit.raw.name]"],
    ]
    assert h.nodes_full == [
        "literal[name=1 type=INT position=[query_depth=1 query_width=0 statement=0 select=0]]",
        "literal[name=2 type=INT position=[query_depth=1 query_width=0 statement=1 select=0]]",
        "column[name=name type=INT properties=[kind=cte table=cte1] position=[statement=0]]",
        "column[name=name type=INT properties=[kind=cte table=cte1] position=[statement=1]]",
        "column[name=name type=VARCHAR properties=[kind=table table=processed schema=fruit]]",
        "column[name=name type=VARCHAR properties=[kind=table table=raw schema=fruit]]",
    ]
    assert [InsertQuery, InsertQuery] == h.query_types
    assert len(h.nodes) == 6
    assert len(h.edges) == 4


def test__cte_chained(holder):
    sql = """
    WITH cte_one AS (
        SELECT name FROM fruit.raw
    ),
    cte_two AS (
        SELECT * FROM cte_one
    )
    INSERT INTO fruit.processed
    SELECT * FROM cte_two;
    """
    h = holder(sql=sql, dialect=DIALECT, with_tables=True)

    assert h.paths == [
        ["column[fruit.raw.name]", "column[cte_one.name]", "column[cte_two.name]", "column[fruit.processed.name]"]
    ]
    assert len(h.nodes) == 4
    assert len(h.edges) == 3


def test__cte_chained_many_to_one(holder):
    sql = """
    WITH single AS (
        SELECT '1' as name, '2' as kind
    ),
    multiple AS (
        SELECT name || kind AS name, name AS label FROM single
    )
    INSERT INTO fruit.processed (name, label)
    SELECT name, label FROM multiple;
    """
    h = holder(sql=sql, dialect=DIALECT, with_tables=True)

    assert h.paths == [
        ['literal["1"]', "column[single.name]", "column[multiple.label]", "column[fruit.processed.label]"],
        [
            'literal["1"]',
            "column[single.name]",
            "function[DPIPE]",
            "column[multiple.name]",
            "column[fruit.processed.name]",
        ],
        [
            'literal["2"]',
            "column[single.kind]",
            "function[DPIPE]",
            "column[multiple.name]",
            "column[fruit.processed.name]",
        ],
    ]
    assert len(h.nodes) == 9
    assert len(h.edges) == 8


def test__cte_star_union_all_with_top_level_with(holder):
    sql = """
    CREATE TABLE users (first_name TEXT, last_name TEXT);
    CREATE TABLE target (first_name TEXT, last_name TEXT);

    INSERT INTO public.target (first_name, last_name)
    WITH c AS (SELECT u.* FROM public.users u)
    SELECT c.* FROM c UNION ALL SELECT u.* FROM public.users u;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.holders[-1].transformed.statement.sql(dialect=DIALECT) == (
        "INSERT INTO public.target (first_name, last_name) "
        "WITH c AS (SELECT u.first_name AS first_name, u.last_name AS last_name FROM public.users AS u) "
        "SELECT c.first_name AS first_name, c.last_name AS last_name FROM c AS c "
        "UNION ALL SELECT u.first_name AS first_name, u.last_name AS last_name FROM public.users AS u"
    )
    assert h.paths == [
        ["column[public.users.first_name]", "column[c.first_name]", "column[public.target.first_name]"],
        ["column[public.users.first_name]", "column[public.target.first_name]"],
        ["column[public.users.last_name]", "column[c.last_name]", "column[public.target.last_name]"],
        ["column[public.users.last_name]", "column[public.target.last_name]"],
    ]


def test__cte_writable_insert_reads_sibling_cte(holder):
    sql = """
    CREATE TABLE users (first_name TEXT, last_name TEXT);
    CREATE TABLE target (first_name TEXT, last_name TEXT);
    CREATE TABLE out_t (first_name TEXT, last_name TEXT);

    WITH s AS (SELECT first_name, last_name FROM users),
         m AS (INSERT INTO target (first_name, last_name)
         SELECT first_name, last_name FROM s RETURNING *)
    INSERT INTO out_t SELECT * FROM m;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.holders[-1].transformed.statement.sql(dialect=DIALECT) == (
        "WITH s AS (SELECT users.first_name AS first_name, users.last_name AS last_name FROM public.users AS users), "
        "m AS (SELECT target.first_name AS first_name, target.last_name AS last_name FROM public.target AS target) "
        "INSERT INTO public.out_t (first_name, last_name) "
        "SELECT m.first_name AS first_name, m.last_name AS last_name FROM m AS m"
    )
    assert [d.transformed.statement.sql(dialect=DIALECT) for d in h.holders[-1].downstream_holders] == [
        "WITH s AS (SELECT users.first_name AS first_name, users.last_name AS last_name FROM public.users AS users) "
        "INSERT INTO public.target (first_name, last_name) "
        "SELECT s.first_name AS first_name, s.last_name AS last_name FROM s AS s "
        "RETURNING target.first_name, target.last_name"
    ]
    assert h.paths == [
        [
            "column[public.users.first_name]",
            "column[s.first_name]",
            "column[public.target.first_name]",
            "column[m.first_name]",
            "column[public.out_t.first_name]",
        ],
        [
            "column[public.users.last_name]",
            "column[s.last_name]",
            "column[public.target.last_name]",
            "column[m.last_name]",
            "column[public.out_t.last_name]",
        ],
    ]


def test__cte_writable_update_from_writable_cte(holder):
    sql = """
    CREATE TABLE users (first_name TEXT, last_name TEXT);
    CREATE TABLE target (first_name TEXT, last_name TEXT);
    CREATE TABLE out_t (first_name TEXT, last_name TEXT);

    WITH m AS (UPDATE target SET last_name = 'N' WHERE first_name = 'Ann' RETURNING first_name, last_name),
         n AS (UPDATE users SET last_name = m.last_name FROM m WHERE users.first_name = m.first_name
               RETURNING users.first_name, users.last_name)
    INSERT INTO out_t SELECT first_name, last_name FROM n;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.holders[-1].transformed.statement.sql(dialect=DIALECT) == (
        "WITH m AS (SELECT target.first_name AS first_name, target.last_name AS last_name FROM public.target AS target), "
        "n AS (SELECT users.first_name AS first_name, users.last_name AS last_name FROM public.users AS users) "
        "INSERT INTO public.out_t (first_name, last_name) "
        "SELECT n.first_name AS first_name, n.last_name AS last_name FROM n AS n"
    )
    assert [d.transformed.statement.sql(dialect=DIALECT) for d in h.holders[-1].downstream_holders] == [
        "INSERT INTO public.target (last_name) SELECT 'N' AS last_name FROM public.target AS target "
        "RETURNING first_name, last_name",
        "WITH m AS (SELECT target.first_name AS first_name, target.last_name AS last_name FROM public.target AS target) "
        "INSERT INTO public.users (last_name) SELECT m.last_name AS last_name FROM m AS m "
        "RETURNING users.first_name, users.last_name",
    ]
    assert h.paths == [
        ["column[public.users.first_name]", "column[n.first_name]", "column[public.out_t.first_name]"],
        [
            'literal["N"]',
            "column[public.target.last_name]",
            "column[m.last_name]",
            "column[public.users.last_name]",
            "column[n.last_name]",
            "column[public.out_t.last_name]",
        ],
    ]


# Bug in sqlglot
def test__insert_values_with_cte_fails(holder):
    with pytest.raises(sqlglot.errors.ParseError) as e:
        sql = """
        INSERT INTO public.target (first_name) WITH c AS (SELECT first_name FROM users) VALUES ((SELECT max(first_name) FROM c));
        """
        holder(sql=sql, dialect=DIALECT)

    assert e.value.args[0].startswith("values does not support CTE.")
