import os
import sys

import pytest

from tests.new_fixtures import holder as holder

sys.path.append(os.path.join(os.path.dirname(__file__), "..", "..", ".."))

DIALECT = "athena"


def test__match_recognize_partition_and_measure(holder):
    sql = """
    CREATE TABLE events (user_id VARCHAR, ts TIMESTAMP, price INT);
    CREATE TABLE target (user_id VARCHAR, start_ts TIMESTAMP);

    INSERT INTO target (user_id, start_ts)
    SELECT mr.user_id, mr.start_ts
    FROM events MATCH_RECOGNIZE (
        PARTITION BY user_id
        ORDER BY ts
        MEASURES FIRST(A.ts) AS start_ts
        ONE ROW PER MATCH
        PATTERN (A)
        DEFINE A AS price > 10
    ) AS mr;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.holders[2].transformed.statement.sql(dialect=DIALECT) == (
        "INSERT INTO awsdatacatalog.default.target (user_id, start_ts) "
        "SELECT events.user_id AS user_id, events.ts AS start_ts FROM awsdatacatalog.default.events AS events"
    )

    assert h.paths == [
        [
            "column[awsdatacatalog.default.events.user_id]",
            "column[awsdatacatalog.default.target.user_id]",
        ],
        [
            "column[awsdatacatalog.default.events.ts]",
            "column[awsdatacatalog.default.target.start_ts]",
        ],
    ]


def test__match_recognize_all_rows_per_match(holder):
    sql = """
    CREATE TABLE events (user_id VARCHAR, ts TIMESTAMP, price INT);
    CREATE TABLE target (user_id VARCHAR, price INT, start_ts TIMESTAMP);

    INSERT INTO target (user_id, price, start_ts)
    SELECT mr.user_id, mr.price, mr.start_ts
    FROM events MATCH_RECOGNIZE (
        PARTITION BY user_id
        ORDER BY ts
        MEASURES FIRST(A.ts) AS start_ts
        ALL ROWS PER MATCH
        PATTERN (A)
        DEFINE A AS price > 10
    ) AS mr;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.holders[2].transformed.statement.sql(dialect=DIALECT) == (
        "INSERT INTO awsdatacatalog.default.target (user_id, price, start_ts) "
        "SELECT events.user_id AS user_id, events.price AS price, events.ts AS start_ts "
        "FROM awsdatacatalog.default.events AS events"
    )

    assert h.paths == [
        [
            "column[awsdatacatalog.default.events.user_id]",
            "column[awsdatacatalog.default.target.user_id]",
        ],
        [
            "column[awsdatacatalog.default.events.price]",
            "column[awsdatacatalog.default.target.price]",
        ],
        [
            "column[awsdatacatalog.default.events.ts]",
            "column[awsdatacatalog.default.target.start_ts]",
        ],
    ]


@pytest.mark.parametrize(
    "rows",
    [
        "ALL ROWS PER MATCH SHOW EMPTY MATCHES",
        "ALL ROWS PER MATCH OMIT EMPTY MATCHES",
        "ALL ROWS PER MATCH WITH UNMATCHED ROWS",
    ],
)
def test__match_recognize_all_rows_per_match_empty_matches(holder, rows):
    sql = f"""
    CREATE TABLE events (user_id VARCHAR, ts TIMESTAMP, price INT);
    CREATE TABLE target (user_id VARCHAR, price INT, start_ts TIMESTAMP);

    INSERT INTO target (user_id, price, start_ts)
    SELECT mr.user_id, mr.price, mr.start_ts
    FROM events MATCH_RECOGNIZE (
        PARTITION BY user_id
        ORDER BY ts
        MEASURES FIRST(A.ts) AS start_ts
        {rows}
        PATTERN (A)
        DEFINE A AS price > 10
    ) AS mr;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.holders[2].transformed.statement.sql(dialect=DIALECT) == (
        "INSERT INTO awsdatacatalog.default.target (user_id, price, start_ts) "
        "SELECT events.user_id AS user_id, events.price AS price, events.ts AS start_ts "
        "FROM awsdatacatalog.default.events AS events"
    )

    assert h.paths == [
        [
            "column[awsdatacatalog.default.events.user_id]",
            "column[awsdatacatalog.default.target.user_id]",
        ],
        [
            "column[awsdatacatalog.default.events.price]",
            "column[awsdatacatalog.default.target.price]",
        ],
        [
            "column[awsdatacatalog.default.events.ts]",
            "column[awsdatacatalog.default.target.start_ts]",
        ],
    ]


@pytest.mark.parametrize(
    "skip",
    [
        "AFTER MATCH SKIP PAST LAST ROW",
        "AFTER MATCH SKIP TO NEXT ROW",
        "AFTER MATCH SKIP TO FIRST A",
    ],
)
def test__match_recognize_after_match_skip(holder, skip):
    sql = f"""
    CREATE TABLE events (user_id VARCHAR, ts TIMESTAMP, price INT);
    CREATE TABLE target (user_id VARCHAR, start_ts TIMESTAMP);

    INSERT INTO target (user_id, start_ts)
    SELECT mr.user_id, mr.start_ts
    FROM events MATCH_RECOGNIZE (
        PARTITION BY user_id
        ORDER BY ts
        MEASURES FIRST(A.ts) AS start_ts
        ONE ROW PER MATCH
        {skip}
        PATTERN (A)
        DEFINE A AS price > 10
    ) AS mr;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.holders[2].transformed.statement.sql(dialect=DIALECT) == (
        "INSERT INTO awsdatacatalog.default.target (user_id, start_ts) "
        "SELECT events.user_id AS user_id, events.ts AS start_ts FROM awsdatacatalog.default.events AS events"
    )

    assert h.paths == [
        [
            "column[awsdatacatalog.default.events.user_id]",
            "column[awsdatacatalog.default.target.user_id]",
        ],
        [
            "column[awsdatacatalog.default.events.ts]",
            "column[awsdatacatalog.default.target.start_ts]",
        ],
    ]


def test__match_recognize_subset(holder):
    sql = """
    CREATE TABLE events (user_id VARCHAR, ts TIMESTAMP, price INT);
    CREATE TABLE target (user_id VARCHAR, start_ts TIMESTAMP);

    INSERT INTO target (user_id, start_ts)
    SELECT mr.user_id, mr.start_ts
    FROM events MATCH_RECOGNIZE (
        PARTITION BY user_id
        ORDER BY ts
        MEASURES FIRST(U.ts) AS start_ts
        ONE ROW PER MATCH
        PATTERN (A B)
        SUBSET U = (A, B)
        DEFINE A AS price > 10, B AS price <= 10
    ) AS mr;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.holders[2].transformed.statement.sql(dialect=DIALECT) == (
        "INSERT INTO awsdatacatalog.default.target (user_id, start_ts) "
        "SELECT events.user_id AS user_id, events.ts AS start_ts FROM awsdatacatalog.default.events AS events"
    )

    assert h.paths == [
        [
            "column[awsdatacatalog.default.events.user_id]",
            "column[awsdatacatalog.default.target.user_id]",
        ],
        [
            "column[awsdatacatalog.default.events.ts]",
            "column[awsdatacatalog.default.target.start_ts]",
        ],
    ]


def test__match_recognize_running_measure(holder):
    sql = """
    CREATE TABLE events (user_id VARCHAR, ts TIMESTAMP, price INT);
    CREATE TABLE target (user_id VARCHAR, last_ts TIMESTAMP);

    INSERT INTO target (user_id, last_ts)
    SELECT mr.user_id, mr.last_ts
    FROM events MATCH_RECOGNIZE (
        PARTITION BY user_id
        ORDER BY ts
        MEASURES RUNNING LAST(A.ts) AS last_ts
        ONE ROW PER MATCH
        PATTERN (A)
        DEFINE A AS price > 10
    ) AS mr;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.holders[2].transformed.statement.sql(dialect=DIALECT) == (
        "INSERT INTO awsdatacatalog.default.target (user_id, last_ts) "
        "SELECT events.user_id AS user_id, events.ts AS last_ts FROM awsdatacatalog.default.events AS events"
    )

    assert h.paths == [
        [
            "column[awsdatacatalog.default.events.user_id]",
            "column[awsdatacatalog.default.target.user_id]",
        ],
        [
            "column[awsdatacatalog.default.events.ts]",
            "column[awsdatacatalog.default.target.last_ts]",
        ],
    ]
