# sqlleaf
## Trace your data
sqlleaf is a tool to help you to understand how your data flows across your data systems by producing detailed, column-level lineage across any SQL query and dialect.

It extends beyond traditional lineage tools by mapping relationships across all kinds of expressions, such as columns, functions, literals and variables.

## Example
Add some SQL queries to a file:
```sql
-- File: example.sql
CREATE TABLE users (name VARCHAR(50), birthday DATE);
CREATE TABLE logins (name VARCHAR(50));

INSERT INTO users (name, birthday)
SELECT LOWER(name) AS name, CURRENT_TIMESTAMP AS birthday
FROM logins;
```
Add some Python code:
```python
sql = open("example.sql").read()

import sqlleaf
lineage = sqlleaf.Lineage()
lineage.generate(sql=sql, dialect="postgres")
lineage.print_paths()
```
View the lineage printed to the console:
```
column[logins.name] -> function[LOWER] -> column[users.name]
function[CURRENT_TIMESTAMP] -> column[users.birthday]
```

## Installation
Available on PyPI:
```
pip3 install sqlleaf
```

## Applications
sqlleaf allows you to build a wide range of new applications on top of SQL databases, such as:
- data tracing and tagging systems, such as personally identifiable information tracking
- lineage-based SQL validators
- auditing systems and historical analysis
- identification of unused columns and tables
- support for database migration correctness
- impact analysis of changes to queries

## Features
### Types of queries
sqlleaf traces lineage across a wide range of DML queries, such as `INSERT`, `UPDATE`, `MERGE`, `CREATE TABLE AS`, `COPY`, `UNLOAD`, CTEs, and many more.

It parses over 30 dialects, extending functionality from the underlying SQL transpiler `sqlglot`.

Here are some basic queries as examples:
```sql
-- Basic CTAS
CREATE TABLE dst AS SELECT * FROM src;

-- Basic UPDATE
UPDATE dst t SET first_name = 'john', age = s.age FROM src s;

-- An INSERT with a CTE (Common Table Expression)
WITH my_cte AS (SELECT 1 AS num) INSERT INTO dst (age) SELECT c.num FROM my_cte c;
```

### Support for dynamic SQL inside PL/pgSQL
You can trace lineage across variables and complex, dynamically constructed statements. This works by analyzing the procedure's inner statements, substituting any arguments and variables, and transforming the statements into the desired queries.

For example, given a query to calculate the row count of an arbitrary table:
```sql
-- Define a PL/pgSQL procedure in Postgres
CREATE PROCEDURE get_maximum_id(schema_name TEXT, table_name TEXT)
AS $$
BEGIN
    EXECUTE format('INSERT INTO target (my_value) SELECT MAX(id) FROM %I.%I', schema_name, table_name);
END;
$$ LANGUAGE plpgsql;

-- Call it
CALL get_maximum_id('public', 'users');
```
sqlleaf extracts and transforms this into the statement:
```sql
INSERT INTO target (my_value) SELECT MAX(id) FROM public.users;
```
and then generates its lineage:
```
column[public.users.id] -> function[MAX] -> column[target.my_value]
```

### User-defined functions
Given a user-defined function or a procedure, sqlleaf will extract the statement's inner queries so that they can be referenced by the calling query:
```sql
-- Create the function
CREATE FUNCTION hello() RETURNS TEXT AS $$
    SELECT 'Hello';
$$ LANGUAGE SQL;

-- Insert its value into a new table
CREATE TABLE dst (my_name VARCHAR);
INSERT INTO dst (my_name) SELECT hello();
```
This will perform inline transformations to produce a new query:
```sql
INSERT INTO dst (my_name) SELECT (SELECT 'hello') AS name;
```
with lineage:
`literal['Hello'] -> column[dst.name]`

If there are multiple functions that are overloaded (same name but different types), sqlleaf will resolve the correct one based on type arguments.

### Stored procedures
Calling procedures is supported, as well as nested procedures whose arguments are propagated:
```sql
CREATE TABLE target (name TEXT);

CREATE PROCEDURE exclaim(INOUT value VARCHAR)
LANGUAGE PLPGSQL
AS $$
BEGIN
    value := value || '!';
END;
$$;

DO $$
DECLARE b VARCHAR := 'hello';
BEGIN
    CALL exclaim(b);  -- Modifies the variable 'b'
    INSERT INTO target (name) SELECT b AS name;
END;
$$;
```
The `INOUT` parameter is recognized, resulting in the transformed query:
```sql
INSERT INTO target (name) SELECT 'hello!' AS name
```
with lineage: `literal["hello!"] -> column[target.name]`


### Pivot, Unpivot, Lateral
Complex transformations such as pivots, unpivots, laterals and table functions are supported.

```sql
-- UNPIVOT example
INSERT INTO dst
SELECT name, amount
FROM src
UNPIVOT (
  amount FOR name IN (john_total AS 'john')
);
```
produces lineage: \
`literal["john"] -> unpivot[] -> column[target.name]` \
`column[source.john_total] -> unpivot[] -> column[target.amount]`

### Iceberg tables


## Integrations
### OpenLineage
sqlleaf integrates with OpenLineage. It currently produces the facets `LineageFacet`, `SQLJobFacet` and `SchemaDatasetFacet`.

It can be generated as follows:
```python
import sqlleaf
lineage = sqlleaf.Lineage()
lineage.generate(sql=sql, dialect="postgres")

from sqlleaf.integrations import openlineage
print(openlineage.lineage_job_facet(lineage, namespace="postgres"))
print(openlineage.lineage_dataset_facets(lineage, namespace="postgres"))
```

## Usage notes
sqlleaf favours accuracy over assumptions or guesswork. Its default mode is to be strict: it requires all tables, views and other objects that a query references to be known, otherwise it cannot know which objects are being read from or written to.

For example, you may receive the error `MappingError: Could not find table 'a'. Did you forget to define a 'CREATE TABLE' statement?`. The solution is to provide `CREATE TABLE` statements before your queries:
```sql
CREATE TABLE target (name VARCHAR); --   <-- this must be provided
INSERT INTO target SELECT 1;
```

Note that you can control the error-handling behaviour by passing a flag to `lineage.generate(on_error="warn")`:
<TODO example>

Caveat 2:
- Objects must be _used_ in order to be included in lineage. For example, the inner statements of a `CREATE PROCEDURE x` query are not included until the procedure is invoked via `CALL` statement.

## Customization
You can bring your own logic for processing SQL expressions and their nodes. 

For example, let's say you only want to include certain functions inside the lineage graph, such as `SUM()`. You would do this by defining a *user-defined hook* and that excludes everything except `SUM()`:
```python
import sqlleaf
lineage = sqlleaf.Lineage()

from sqlleaf.lineage import Hook
from sqlleaf.models.node import FunctionNode

# Register a hook that only collects certain functions
hook = Hook(name="only_sum", kind=FunctionNode, func=lambda n: n.name == "SUM")
lineage.register_hooks(hooks=[hook])
```
When you run `lineage.generate()`, the only functions that are included as nodes are those named `SUM`.

## Examples
Below are examples of SQL queries and their corresponding lineages.

#### 1. Simple INSERT
```sql
INSERT INTO dst (name) VALUES (3);
```
`literal[3] -> column[dst.name]`

#### 2. JSONPath selectors
```sql
INSERT INTO dst SELECT jsonblob ->> 'fruits' -> 'apple' AS name FROM src;
```
`column[src.name] → jsonpath[.fruits.apple] → column[dst.name]`

#### 3. Using variables via SET
```snowflake
SET b = 'src';
CREATE TABLE dst AS SELECT col1 FROM IDENTIFIER($b);
```
`column[SRC.COL1] → column[DST.COL1]`

#### 4. COPY queries
It's important to be able to trace movements between columns and external systems. We can represent such systems using various node kinds - for example, stdin or stdout:
```sql
COPY dst TO STDOUT;
```
`column[dst.col1] → stream[stdout]` \
`column[dst.col2] → stream[stdout] `

or a program:
```sql
COPY dst TO PROGRAM 'gzip > /tmp/data.csv.gz';
```
`column[dst.col1] → program[gzip]` \
`column[dst.col2] → program[gzip] `

#### 5. UNLOAD query
```redshift
UNLOAD ('SELECT name FROM src') TO 's3://dst-bucket/name-prefix' IAM_ROLE '...';
```
`column[src.name] → column[name path=s3://dst-bucket/name-prefix]`

#### 6. Sequences
```sql
CREATE SEQUENCE my_serial START 101;
INSERT INTO dst (age) SELECT nextval('my_serial') as age;
```
`sequence[my_serial] → column[dst.age]`

#### 7. An UPDATE with inner CTEs containing UPDATEs that return their old and new columns
sqlleaf expands the `RETURNING *` expression into the correct columns and connects them together:
```sql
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
```
`column[fruit.raw.age] -> column[first_cte.age] -> column[fruit.processed.age]` \
`literal["pear"] -> column[fruit.raw.name]` \
`literal["tomato"] -> column[fruit.raw.name]`

#### 8. PREPARE and EXECUTE
Set the search path in Postgres and run some queries:
```sql
SET search_path = "$user", public;

CREATE TABLE source(name VARCHAR, amount INT);
CREATE TABLE target(name VARCHAR, amount INT);

PREPARE my_plan AS INSERT INTO public.target SELECT * FROM public.source;
EXECUTE my_plan;
```
`column[public.source.name] -> column[public.target.name]` \
`column[public.source.amount] -> column[public.target.amount]`

## Searching the lineage
If you need to search the graph, you can use any of the graph traversal functions from `networkx`, the underlying graph library that sqlleaf uses.

There are currently no dedicated search APIs for sqlleaf. These will be developed in an upcoming major release.

There are various functions for printing the lineage: `print_paths()`, `print_tree()`, and `print_json()`.

## Graphs, edges and nodes
Every node that is generated and added to the graph receives its own copy *except for* columns.
In other words, if we have the query:
```sql
SELECT UPPER('a'), UPPER('b')
```

We separate the two function calls `UPPER()` into separate nodes on the graph. This is to keep the graph organised and simple:
1) it prevents nodes from having too many edges
2) it ensures that paths along the graph are kept separate
3) it enables applications such as impact analysis

This is achieved by including the position of each node within its name when calculating its identity.

### Node identities
A node can be represented using two forms:
- its friendly name: `function[ADD]`
- its full name: `function[name=ADD type=INT position=[query_depth=0 query_width=0 statement=0 select=0]]"`

Each of the numbers inside the `position` structure define a coordinate that makes it unique within a single query and across many queries. More information can be found inside the [context class](sqlleaf/models/context.py)

### Node types
There are currently 20+ node types. These include `ColumnNode`, `LiteralNode`, and `FunctionNode`. For the full list, see [Node types](sqlleaf/models/node/__init__.py)

## Dialect support
- Postgres: Supported features include: table inheritance, writable CTEs, updatable views, <TODO>
- MySQL: Invisible columns, <TODO>
- T-SQL: <TOOD>

## Limitations
- Many of the dialects are incomplete. Postgres and PL/pgSQL have been mapped out extensively (see the test cases in [tests/postgres](tests/postgres/__init__.py), but most of the dialects do not have their own specific features parsed into graphs yet. Dialects that do have features are Athena, Redshift, MySQL and Snowflake; the others have not been implemented at all yet.

- sqlleaf does not support data deletion. Statements like `DELETE`, `TRUNCATE` or `DROP TABLE` currently have no effect. They will in the future.
