import os
import sys

from sqlglot import exp

from sqlleaf.models.query import UserDefinedFunctionQuery
from tests.new_fixtures import holder as holder

sys.path.append(os.path.join(os.path.dirname(__file__), "..", "..", ".."))

DIALECT = "postgres"


def test__udf_composite_field_uses_declared_position(holder):
    sql = """
    CREATE FUNCTION get_pairs() RETURNS TABLE (a INT, b TEXT) AS $$
        SELECT 7 AS body_x, CAST('x' AS TEXT) AS body_y
    $$ LANGUAGE SQL;
    CREATE TABLE dest (a INT, b TEXT);
    INSERT INTO dest SELECT (get_pairs()).a, (get_pairs()).b;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.holders[-1].transformed.statement.sql(dialect=DIALECT) == (
        "INSERT INTO public.dest (a, b) SELECT 7 AS a, CAST('x' AS TEXT) AS b"
    )
    assert h.paths == [
        ["literal[7]", "column[public.dest.a]"],
        ['literal["x"]', "function[CAST]", "column[public.dest.b]"],
    ]


def test__udf_composite_star_keeps_set_returning_calls_in_lockstep(holder):
    sql = """
    CREATE TABLE items (a INT, b TEXT);
    CREATE FUNCTION get_pairs() RETURNS TABLE (a INT, b TEXT) AS $$
        SELECT p.a, p.b FROM items p
    $$ LANGUAGE SQL;
    CREATE FUNCTION extra() RETURNS INT AS $$ SELECT 7 $$ LANGUAGE SQL;
    CREATE TABLE dest (a INT, b TEXT, c INT);
    INSERT INTO dest SELECT (get_pairs()).*, extra();
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.holders[-1].transformed.statement.sql(dialect=DIALECT) == (
        "INSERT INTO public.dest (a, b, c) SELECT (get_pairs._r).f1 AS a, (get_pairs._r).f2 AS b, 7 AS c "
        "FROM (SELECT ROW(p.a, p.b) AS _r FROM public.items AS p) AS get_pairs"
    )
    assert h.paths == [
        ["column[public.items.a]", "row[]", "column[get_pairs._r]", "column[public.dest.a]"],
        ["column[public.items.b]", "row[]", "column[get_pairs._r]", "column[public.dest.b]"],
        ["literal[7]", "column[public.dest.c]"],
    ]


def test__udf_set_returning_single_column_body_reading_a_table(holder):
    sql = """
    CREATE TABLE items (a INT, b TEXT);
    CREATE FUNCTION get_one() RETURNS TABLE (a INT) AS $$ SELECT p.a FROM items p $$ LANGUAGE SQL;
    CREATE TABLE dest (a INT);
    INSERT INTO dest SELECT (get_one()).a;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.holders[-1].transformed.statement.sql(dialect=DIALECT) == (
        "INSERT INTO public.dest (a) SELECT p.a AS a FROM public.items AS p"
    )
    assert h.paths == [["column[public.items.a]", "column[public.dest.a]"]]


def test__udf_set_returning_star_body_expands_all_fields(holder):
    sql = """
    CREATE TABLE items (a INT, b TEXT);
    CREATE FUNCTION get_pairs() RETURNS TABLE (a INT, b TEXT) AS $$ SELECT p.* FROM items p $$ LANGUAGE SQL;
    CREATE TABLE dest (a INT, b TEXT);
    INSERT INTO dest SELECT (get_pairs()).*;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.holders[-1].transformed.statement.sql(dialect=DIALECT) == (
        "INSERT INTO public.dest (a, b) SELECT (get_pairs._r).f1 AS a, (get_pairs._r).f2 AS b "
        "FROM (SELECT ROW(p.a, p.b) AS _r FROM public.items AS p) AS get_pairs"
    )
    assert h.paths == [
        ["column[public.items.a]", "row[]", "column[get_pairs._r]", "column[public.dest.a]"],
        ["column[public.items.b]", "row[]", "column[get_pairs._r]", "column[public.dest.b]"],
    ]


def test__udf_set_returning_star_body_single_field(holder):
    sql = """
    CREATE TABLE items (a INT, b TEXT);
    CREATE FUNCTION get_pairs() RETURNS TABLE (a INT, b TEXT) AS $$ SELECT p.* FROM items p $$ LANGUAGE SQL;
    CREATE TABLE dest (a TEXT);
    INSERT INTO dest SELECT (get_pairs()).b;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.holders[-1].transformed.statement.sql(dialect=DIALECT) == (
        "INSERT INTO public.dest (a) SELECT (get_pairs._r).f2 AS a "
        "FROM (SELECT ROW(p.a, p.b) AS _r FROM public.items AS p) AS get_pairs"
    )
    assert h.paths == [["column[public.items.b]", "row[]", "column[get_pairs._r]", "column[public.dest.a]"]]


def test__udf_composite_star_reduces_a_named_row_result_by_position(holder):
    sql = """
    CREATE TABLE items (a INT, b TEXT);
    CREATE FUNCTION get_pair() RETURNS items AS $$ SELECT p.* FROM items p LIMIT 1 $$ LANGUAGE SQL;
    CREATE TABLE dest (a INT, b TEXT);
    INSERT INTO dest SELECT (get_pair()).*;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.holders[-1].transformed.statement.sql(dialect=DIALECT) == (
        "INSERT INTO public.dest (a, b) SELECT (SELECT p.a AS a FROM public.items AS p LIMIT 1) AS a, "
        "(SELECT p.b AS b FROM public.items AS p LIMIT 1) AS b"
    )
    assert h.paths == [
        ["column[public.items.a]", "column[public.dest.a]"],
        ["column[public.items.b]", "column[public.dest.b]"],
    ]


def test__udf_composite_star_preserves_a_filtered_body(holder):
    sql = """
    CREATE TABLE items (a INT, b TEXT);
    CREATE FUNCTION filtered_pair() RETURNS items AS $$ SELECT p.* FROM items p WHERE p.a = 7 $$ LANGUAGE SQL;
    CREATE TABLE dest (a INT, b TEXT);
    INSERT INTO dest SELECT (filtered_pair()).*;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.holders[-1].transformed.statement.sql(dialect=DIALECT) == (
        "INSERT INTO public.dest (a, b) SELECT (filtered_pair._r).f1 AS a, (filtered_pair._r).f2 AS b "
        "FROM (SELECT ROW(p.a, p.b) AS _r FROM public.items AS p) AS filtered_pair"
    )
    assert h.paths == [
        ["column[public.items.a]", "row[]", "column[filtered_pair._r]", "column[public.dest.a]"],
        ["column[public.items.b]", "row[]", "column[filtered_pair._r]", "column[public.dest.b]"],
    ]


def test__udf_composite_star_does_not_expand_anonymous_record(holder):
    sql = """
    CREATE FUNCTION unnamed_pair() RETURNS record AS $$ SELECT 7, 'x'::text $$ LANGUAGE SQL;
    CREATE TABLE dest (a INT);
    INSERT INTO dest SELECT (unnamed_pair()).*;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.holders[-1].transformed.statement.sql(dialect=DIALECT) == (
        "INSERT INTO public.dest (a) SELECT (UNNAMED_PAIR()).* AS a"
    )
    assert h.paths == [["star[*]", "column[public.dest.a]"]]


def test__udf_rows_from_composite_return_with_column_alias(holder):
    sql = """
    CREATE TABLE target (first_name TEXT, last_name TEXT);
    CREATE FUNCTION get_pairs() RETURNS TABLE(first_name TEXT, last_name TEXT) AS $$
        SELECT 'a'::text, 'b'::text
    $$ LANGUAGE SQL;
    INSERT INTO public.target (first_name, last_name)
    SELECT s.* FROM ROWS FROM (get_pairs()) AS s(first_name, last_name);
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.holders[-1].transformed.statement.sql(dialect=DIALECT) == (
        "INSERT INTO public.target (first_name, last_name) SELECT s.first_name AS first_name, s.last_name AS last_name "
        "FROM (SELECT CAST('a' AS TEXT) AS first_name, CAST('b' AS TEXT) AS last_name) AS s"
    )
    assert h.paths == [
        ['literal["a"]', "function[CAST]", "column[s.first_name]", "column[public.target.first_name]"],
        ['literal["b"]', "function[CAST]", "column[s.last_name]", "column[public.target.last_name]"],
    ]


def to_sql(expressions: list[exp.Expr]) -> list[str]:
    return [e.sql(dialect="postgres") for e in expressions]


def test__udf_void_return(holder):
    sql = """
    CREATE FUNCTION hello() RETURNS void AS 'SELECT 1;' LANGUAGE SQL;

    CREATE TABLE target(age INT);
    INSERT INTO public.target (age) SELECT hello();
    """
    h = holder(sql=sql, dialect=DIALECT)

    query = h.holders[0].original
    assert isinstance(query, UserDefinedFunctionQuery)

    assert query.function_name == "hello"
    assert query.schema_name is None
    assert query.return_type == exp.DataType.build("NULL")
    assert query.language == "sql"

    assert h.paths == [["null[NULL]", "column[public.target.age]"]]
    assert len(h.nodes) == 2
    assert len(h.edges) == 1

    insert_query = h.holders[2]
    insert_after = ["INSERT INTO public.target (age) SELECT NULL AS age"]

    actual_after = [insert_query.transformed.statement]
    assert to_sql(actual_after) == insert_after


# If a function returns more than one column, ensure that its 'returned column names' are the name of the parameter (if provided)
# or 'column<N>' if no name is provided, where N is the position of the parameter in the function's list.


def test__udf_inout_parameter(holder):
    sql = """
    CREATE FUNCTION hello(INOUT username TEXT DEFAULT 'User', INOUT TEXT DEFAULT 'Hi') AS $$
        SELECT $2 || ' ' || $1, 'Goodbye ' || $1;
    $$ LANGUAGE SQL;

    CREATE TABLE target(msg VARCHAR, bye VARCHAR);
    INSERT INTO public.target (msg, bye) SELECT * FROM hello();
    """
    h = holder(sql=sql, dialect=DIALECT)

    query = h.holders[0].original
    assert isinstance(query, UserDefinedFunctionQuery)

    assert query.function_name == "hello"
    assert query.schema_name is None
    # Multiple INOUT parameters means it returns a set of columns (effectively a table)
    assert query.return_columns == [
        exp.ColumnDef(this=exp.to_identifier("username"), kind=exp.DType.TEXT.into_expr()),
        exp.ColumnDef(this=exp.to_identifier("column2"), kind=exp.DType.TEXT.into_expr()),
    ]
    assert query.language == "sql"

    # Check substitution for the first INSERT
    insert_query_1 = h.holders[2]
    insert_after_1 = [
        "INSERT INTO public.target (msg, bye) SELECT hello.username AS msg, hello.column2 AS bye FROM (SELECT 'Hi User' AS username, 'Goodbye User' AS column2) AS hello"
    ]
    actual_after_1 = [insert_query_1.transformed.statement]
    assert to_sql(actual_after_1) == insert_after_1


def test__udf_in_out_inout_parameters(holder):
    sql = """
    CREATE FUNCTION hello(
        IN username TEXT,
        INOUT middle_name TEXT,
        OUT last_name VARCHAR
    ) AS $$
        SELECT UPPER(middle_name), LOWER(username);
    $$ LANGUAGE SQL;

    CREATE TABLE target(name1 VARCHAR, name2 VARCHAR);
    INSERT INTO public.target(name1, name2) SELECT * FROM hello(username => 'Hello', middle_name => 'There');
    """

    h = holder(sql=sql, dialect=DIALECT)

    query = h.holders[0].original
    assert isinstance(query, UserDefinedFunctionQuery)

    assert query.function_name == "hello"
    assert query.schema_name is None
    # Multiple INOUT parameters means it returns a set of columns (effectively a table)
    assert query.return_columns == [
        exp.ColumnDef(this=exp.to_identifier("middle_name"), kind=exp.DType.TEXT.into_expr()),
        exp.ColumnDef(this=exp.to_identifier("last_name"), kind=exp.DType.VARCHAR.into_expr()),
    ]
    assert query.language == "sql"

    # Check substitution for the first INSERT
    insert_query_1 = h.holders[2]
    insert_after_1 = [
        "INSERT INTO public.target (name1, name2) SELECT hello.middle_name AS name1, hello.last_name AS name2 FROM (SELECT UPPER('There') AS middle_name, LOWER('Hello') AS last_name) AS hello"
    ]
    actual_after_1 = [insert_query_1.transformed.statement]
    assert to_sql(actual_after_1) == insert_after_1


def test__udf_table_no_params(holder):
    sql = """
    CREATE FUNCTION hello() RETURNS TABLE(property TEXT, value TEXT) AS $$
        SELECT 'prop', 'val';
    $$ LANGUAGE SQL;
    CREATE TABLE target(name1 VARCHAR, name2 VARCHAR, age INT);
    INSERT INTO public.target (name1, name2) SELECT * FROM hello();
    """

    h = holder(sql=sql, dialect=DIALECT)

    query = h.holders[0].original
    assert isinstance(query, UserDefinedFunctionQuery)

    assert query.function_name == "hello"
    assert query.schema_name is None
    # Multiple INOUT parameters means it returns a set of columns (effectively a table)
    assert query.return_columns == [
        exp.ColumnDef(this=exp.to_identifier("property"), kind=exp.DType.TEXT.into_expr()),
        exp.ColumnDef(this=exp.to_identifier("value"), kind=exp.DType.TEXT.into_expr()),
    ]
    assert query.language == "sql"

    insert_query_1 = h.holders[2]
    insert_after_1 = [
        "INSERT INTO public.target (name1, name2) SELECT hello.property AS name1, hello.value AS name2 FROM (SELECT 'prop' AS property, 'val' AS value) AS hello"
    ]
    actual_after_1 = [insert_query_1.transformed.statement]
    assert to_sql(actual_after_1) == insert_after_1


def test__udf_table_and_values(holder):
    sql = """
    CREATE FUNCTION hello(username TEXT) RETURNS TABLE(property TEXT, value TEXT) AS $$
        VALUES ('greeting', 'Hello ' || username)
    $$ LANGUAGE SQL;

    CREATE TABLE target(name1 VARCHAR, name2 VARCHAR, age INT);
    INSERT INTO public.target (name1, name2, age) SELECT *, 1 FROM hello('John');
    """

    h = holder(sql=sql, dialect=DIALECT)

    query = h.holders[0].original
    assert isinstance(query, UserDefinedFunctionQuery)

    assert query.function_name == "hello"
    assert query.schema_name is None
    assert query.return_columns == [
        exp.ColumnDef(this=exp.to_identifier("property"), kind=exp.DType.TEXT.into_expr()),
        exp.ColumnDef(this=exp.to_identifier("value"), kind=exp.DType.TEXT.into_expr()),
    ]
    assert query.language == "sql"

    insert_query_1 = h.holders[2]
    insert_after_1 = [
        "INSERT INTO public.target (name1, name2, age) SELECT hello.property AS name1, hello.value AS name2, 1 AS age FROM (SELECT 'greeting' AS property, 'Hello John' AS value) AS hello"
    ]
    actual_after_1 = [insert_query_1.transformed.statement]
    assert to_sql(actual_after_1) == insert_after_1


def test__udf_composite_type(holder):
    sql = """
    CREATE TYPE person AS (name1 TEXT, age1 INT);
    CREATE FUNCTION hello (text) RETURNS person AS $$
        SELECT $1, 50;
    $$ LANGUAGE SQL;

    CREATE TABLE target(name VARCHAR, age INT);
    INSERT INTO public.target (name, age) SELECT * FROM hello('John');
    """
    h = holder(sql=sql, dialect=DIALECT)

    query = h.holders[1].original
    assert isinstance(query, UserDefinedFunctionQuery)

    assert query.function_name == "hello"
    assert query.schema_name is None
    assert query.return_type.this == exp.DataType.Type.USERDEFINED
    assert query.return_type.args["kind"].this == "person"
    assert query.return_columns == [
        exp.ColumnDef(this=exp.to_identifier("name1"), kind=exp.DataType.build("TEXT")),
        exp.ColumnDef(this=exp.to_identifier("age1"), kind=exp.DataType.build("INT")),
    ]
    assert query.language == "sql"

    assert sorted(h.paths) == [
        ['literal["John"]', "column[hello.name1]", "column[public.target.name]"],
        ["literal[50]", "column[hello.age1]", "column[public.target.age]"],
    ]

    insert_after_1 = [
        "INSERT INTO public.target (name, age) SELECT hello.name1 AS name, hello.age1 AS age FROM (SELECT 'John' AS name1, 50 AS age1) AS hello"
    ]
    actual_after_1 = [h.holders[3].transformed.statement]
    assert to_sql(actual_after_1) == insert_after_1


def test__udf_type_return(holder):
    sql = """
    CREATE TYPE person AS (name1 TEXT, age1 INT);
    CREATE FUNCTION hello (text) RETURNS person AS $$
        SELECT ROW('Bob', 75)::person;
    $$ LANGUAGE SQL;

    CREATE TABLE target(name VARCHAR, age INT);
    INSERT INTO public.target (name, age) SELECT * FROM hello('John');
    """
    h = holder(sql=sql, dialect=DIALECT)

    query = h.holders[1].original
    assert isinstance(query, UserDefinedFunctionQuery)

    assert query.function_name == "hello"
    assert query.schema_name is None
    assert query.return_type.this == exp.DataType.Type.USERDEFINED
    assert query.return_type.args["kind"].this == "person"
    assert query.return_columns == [
        exp.ColumnDef(this=exp.to_identifier("name1"), kind=exp.DataType.build("TEXT")),
        exp.ColumnDef(this=exp.to_identifier("age1"), kind=exp.DataType.build("INT")),
    ]
    assert query.language == "sql"

    assert sorted(h.paths) == [
        ['literal["Bob"]', "column[hello.name1]", "column[public.target.name]"],
        ["literal[75]", "column[hello.age1]", "column[public.target.age]"],
    ]

    insert_query_1 = h.holders[3]
    insert_after_1 = [
        "INSERT INTO public.target (name, age) SELECT hello.name1 AS name, hello.age1 AS age FROM (SELECT 'Bob' AS name1, 75 AS age1) AS hello"
    ]
    actual_after_1 = [insert_query_1.transformed.statement]
    assert to_sql(actual_after_1) == insert_after_1


def test__udf_table_return(holder):
    sql = """
    CREATE TABLE people(name VARCHAR, age INT);

    CREATE FUNCTION hello() RETURNS people AS $$
        SELECT ROW('Mary', 25)::people;
    $$ LANGUAGE SQL;

    CREATE TABLE target(name VARCHAR, age INT);
    INSERT INTO public.target (name, age) SELECT * FROM hello();
    """
    h = holder(sql=sql, dialect=DIALECT)

    query = h.holders[1].original
    assert isinstance(query, UserDefinedFunctionQuery)

    assert query.function_name == "hello"
    assert query.schema_name is None
    assert query.return_type.this == exp.DataType.Type.USERDEFINED
    assert query.return_type.args["kind"].sql(dialect=DIALECT) == "people"
    assert query.return_columns == [
        exp.ColumnDef(this=exp.to_identifier("name"), kind=exp.DataType.build("VARCHAR")),
        exp.ColumnDef(this=exp.to_identifier("age"), kind=exp.DataType.build("INT")),
    ]
    assert query.language == "sql"

    assert sorted(h.paths) == [
        ['literal["Mary"]', "column[hello.name]", "column[public.target.name]"],
        ["literal[25]", "column[hello.age]", "column[public.target.age]"],
    ]

    insert_after_1 = [
        "INSERT INTO public.target (name, age) SELECT hello.name AS name, hello.age AS age FROM (SELECT 'Mary' AS name, 25 AS age) AS hello"
    ]
    actual_after_1 = [h.holders[3].transformed.statement]
    assert to_sql(actual_after_1) == insert_after_1


def test__udf_schema_table_return(holder):
    sql = """
    CREATE TABLE earth.people(name VARCHAR, age INT);

    CREATE FUNCTION hello() RETURNS earth.people AS $$
        SELECT ROW('Mary', 25)::earth.people;
    $$ LANGUAGE SQL;

    CREATE TABLE target(name VARCHAR, age INT);
    INSERT INTO public.target (name, age) SELECT * FROM hello();
    """
    h = holder(sql=sql, dialect=DIALECT)

    query = h.holders[1].original
    assert isinstance(query, UserDefinedFunctionQuery)

    assert query.function_name == "hello"
    assert query.schema_name is None
    assert query.return_type.this == exp.DataType.Type.USERDEFINED
    assert query.return_type.args["kind"].sql(dialect=DIALECT) == "earth.people"
    assert query.return_columns == [
        exp.ColumnDef(this=exp.to_identifier("name"), kind=exp.DataType.build("VARCHAR", dialect=DIALECT)),
        exp.ColumnDef(this=exp.to_identifier("age"), kind=exp.DataType.build("INT", dialect=DIALECT)),
    ]
    assert query.language == "sql"

    insert_after_1 = [
        "INSERT INTO public.target (name, age) SELECT hello.name AS name, hello.age AS age FROM (SELECT 'Mary' AS name, 25 AS age) AS hello"
    ]
    actual_after_1 = [h.holders[3].transformed.statement]
    assert to_sql(actual_after_1) == insert_after_1


def test__udf_composite_scalar_call_wrapped_in_row_cast(holder):
    sql = """
    CREATE TABLE users(first_name text, last_name text);
    CREATE TABLE target(first_name text, last_name text);
    CREATE TYPE person AS (first_name text, last_name text);
    CREATE FUNCTION get_users() RETURNS person AS $$ SELECT m.* FROM users m LIMIT 1 $$ LANGUAGE SQL;
    INSERT INTO public.target (first_name, last_name) SELECT (x.r).* FROM (SELECT get_users() AS r) x;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.holders[-1].transformed.statement.sql(dialect=DIALECT) == (
        "INSERT INTO public.target (first_name, last_name) "
        "SELECT (x.r).first_name AS first_name, (x.r).last_name AS last_name FROM "
        "(SELECT CAST(ROW(m.first_name, m.last_name) AS person) AS r FROM public.users AS m LIMIT 1) AS x"
    )
    assert h.paths == [
        ["column[public.users.first_name]", "row[]", "column[x.r]", "column[public.target.first_name]"],
        ["column[public.users.last_name]", "row[]", "column[x.r]", "column[public.target.last_name]"],
    ]


def test__udf_returns_table_scalar_call_is_anonymous_row(holder):
    sql = """
    CREATE FUNCTION get_pairs() RETURNS TABLE(first_name TEXT, last_name TEXT) AS $$
        SELECT 'a'::text, 'b'::text
    $$ LANGUAGE SQL;
    CREATE TABLE target (p RECORD);
    INSERT INTO target (p) SELECT get_pairs();
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.holders[-1].transformed.statement.sql(dialect=DIALECT) == (
        "INSERT INTO public.target (p) SELECT ROW(CAST('a' AS TEXT), CAST('b' AS TEXT)) AS p"
    )
    assert h.paths == [
        ['literal["a"]', "function[CAST]", "row[]", "column[public.target.p]"],
        ['literal["b"]', "function[CAST]", "row[]", "column[public.target.p]"],
    ]


def test__udf_returns_table_from_call_is_two_columns(holder):
    sql = """
    CREATE FUNCTION get_pairs() RETURNS TABLE(first_name TEXT, last_name TEXT) AS $$
        SELECT 'a'::text, 'b'::text
    $$ LANGUAGE SQL;
    CREATE TABLE target (first_name TEXT, last_name TEXT);
    INSERT INTO target SELECT * FROM get_pairs();
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.holders[-1].transformed.statement.sql(dialect=DIALECT) == (
        "INSERT INTO public.target (first_name, last_name) SELECT get_pairs.first_name AS first_name, "
        "get_pairs.last_name AS last_name FROM (SELECT CAST('a' AS TEXT) AS first_name, CAST('b' AS TEXT) AS last_name) AS get_pairs"
    )
    assert h.paths == [
        ['literal["a"]', "function[CAST]", "column[get_pairs.first_name]", "column[public.target.first_name]"],
        ['literal["b"]', "function[CAST]", "column[get_pairs.last_name]", "column[public.target.last_name]"],
    ]


def test__udf_lateral_table_function_with_functional_notation(holder):
    sql = """
    CREATE TABLE users(first_name text, last_name text);
    CREATE TABLE target(first_name text, last_name text);
    CREATE FUNCTION get_pairs() RETURNS TABLE(first_name text, last_name text) AS $$ SELECT 'a'::text, 'b'::text $$ LANGUAGE SQL;
    INSERT INTO public.target (first_name, last_name) SELECT first_name(u), p.last_name FROM public.users u CROSS JOIN LATERAL get_pairs() p;
    """
    h = holder(sql=sql, dialect=DIALECT)

    assert h.holders[-1].transformed.statement.sql(dialect=DIALECT) == (
        "INSERT INTO public.target (first_name, last_name) SELECT u.first_name AS first_name, p.last_name AS last_name "
        "FROM public.users AS u CROSS JOIN LATERAL (SELECT CAST('a' AS TEXT) AS a, CAST('b' AS TEXT) AS b) AS p(first_name, last_name)"
    )
    assert h.paths == [
        ["column[public.users.first_name]", "column[public.target.first_name]"],
        ['literal["b"]', "function[CAST]", "column[p.last_name]", "column[public.target.last_name]"],
    ]
