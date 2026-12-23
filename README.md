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
lineage = sqlleaf.lineage(sql, dialect="postgres")

# Print the paths
lineage.paths
```
And see the lineage for every statement:
```
column[logins.name] -> function[LOWER] -> column[users.name]
function[CURRENT_TIMESTAMP] -> column[users.birthday]
```

## Installation
Try it out! Available on PyPI:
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
sqlleaf traces lineage across a wide range of DML queries, such as `INSERT`, `UPDATE`, `MERGE`, `CREATE TABLE AS`, `COPY`, `UNLOAD`, and many, many more.

It parses over 30 dialects, extending functionality from the underlying SQL transpiler `sqlglot`.

Throw your gnarliest queries at it and see it work!

Below are some examples of various queries.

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
INSERT INTO public.dst (my_name) SELECT 'Hello' AS my_name;
```
with lineage:
`literal["Hello"] -> column[public.dst.my_name]`

If there are multiple functions that are overloaded (same name but different types), sqlleaf will resolve the correct one based on type arguments.


### Support for dynamic SQL inside PL/pgSQL
You can trace lineage across variables and complex, dynamically constructed statements. This works by analyzing the procedure's inner statements, substituting any arguments and variables, and transforming the statements into the desired queries.

For example, given a query to calculate the row count of an arbitrary table:
```sql
CREATE TABLE target (my_value INT);
CREATE TABLE users (id INT);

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
sqlleaf extracts, qualifies and transforms this into the statement:
```sql
INSERT INTO target (my_value) SELECT MAX(id) FROM public.users;
```
and then generates its lineage:
```
column[public.users.id] -> function[MAX] -> column[target.my_value]
```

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
`literal["john"] -> column[dst.name]` \
`column[src.john_total] -> column[dst.amount]`

### Row constructors and star expansion
Star expansions such as `f.*` are expanded into their individual columns, and `ROW(...)` constructors are tracked in their own nodes. 
For example, given a query that builds a row from each element of an unnested array:
```sql
CREATE TABLE dest (result TEXT);
INSERT INTO dest SELECT ROW(f.*) FROM UNNEST(ARRAY[5, 6]) WITH ORDINALITY AS f;
```
In Postgres, this normally produces the table:
```
 result
--------
 (5,1)
 (6,2)
(2 rows)
```
sqlleaf will perform transformations to expand it to a query with complete information:
```sql
INSERT INTO public.dest (result) SELECT ROW(f.f, f.ordinality) AS result FROM UNNEST(ARRAY[5, 6]) WITH ORDINALITY AS f(f, ordinality);
```
with the following lineage (notice how `5` and `6` stay on their own paths, even though they share the same `ROW`):
```
literal[5] -> array[] -> function[UNNEST] -> column[f.f] -> row[] -> column[public.dest.result]
literal[6] -> array[] -> function[UNNEST] -> column[f.f] -> row[] -> column[public.dest.result]
series[] -> column[f.ordinality] -> row[] -> column[public.dest.result]
```

This example demonstrates a few more node types:
- **Arrays** are represented as `array[]`, as they are often considered as a function/transformation
- **Row constructors** are represented as `row[]`. Similar to arrays, they transform inputs into a single item
- The **`WITH ORDINALITY`** clause is represented using a `series[]` node, as it is an anonymous incrementing integer. It is unique per occurrence. 

## Integrations
### OpenLineage
sqlleaf integrates with OpenLineage. It currently produces the facets `LineageJobFacet`, `LineageDatasetFacet`, `SQLJobFacet` and `SchemaDatasetFacet`.

It can be generated as follows:
```python
import sqlleaf
lineage = sqlleaf.lineage(sql="...", dialect="postgres")

from sqlleaf.integrations import openlineage
print(openlineage.lineage_job_facet(lineage, namespace="postgres"))
print(openlineage.lineage_dataset_facets(lineage, namespace="postgres"))
```

## Usage notes

Lineage can be built up incrementally by calling `add()` on a single `Lineage` object. This ensures state is tracked across calls:
```python
import sqlleaf
lin = sqlleaf.Lineage()

lin.add(sql="CREATE TABLE src (a INT, b INT); CREATE TABLE dst (total INT);", dialect="postgres")
# <Lineage: 2 queries, 0 nodes, 0 edges>

lin.add(sql="INSERT INTO dst SELECT a AS total FROM src;")
# <Lineage: 3 queries, 2 nodes, 1 edge>
```

### Rules to keep in mind

sqlleaf favours accuracy over assumptions or guesswork. In saying this, there are some rules to keep in mind.

1. **All tables, views and other objects that a query references must defined first.** Otherwise, sqlleaf cannot know which objects are being read from or written to and would have to resort to guessing.

For example, you may receive the error:
```
MappingError: Could not find table 'a'. Did you forget to define a 'CREATE TABLE' statement?
```
The solution is to provide the `CREATE TABLE` statements before your queries:
```sql
CREATE TABLE target (name VARCHAR); --  <-- this statement must be provided first
INSERT INTO target SELECT 1;
```

2. **Objects must be referenced or used in order to be included as lineage.**

For example, the inner statements of a `CREATE PROCEDURE` query are _not_ included until the procedure is invoked via `CALL` statement. This is because such queries are often parameterized and therefore require substitution for us to know what the inner statements actually are.

## Customization
sqlleaf is extensible! If you don't like how the lineage graph is constructed, you can change that.

To bring your own logic for processing SQL expressions and their nodes, use the Hook class.

Let's say you only want to include certain functions inside the graph, such as `SUM()`. Add a *user-defined hook* and that excludes everything except `SUM()`:
```python
import sqlleaf
lineage = sqlleaf.Lineage()

from sqlleaf.models.hook import Hook
from sqlleaf.models.node import FunctionNode

# Register a hook that only collects certain functions
hook = Hook(name="only_sum", kind=FunctionNode, func=lambda n: n if n.name == "SUM" else None)
lineage.register_hooks(hooks=[hook])
```
Then, when you run `lineage.add()`, only functions named `SUM` are included as nodes whenever a function is found.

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
`column[src.jsonblob] → jsonpath[.fruits.apple] → column[dst.name]`

#### 3. Using variables via SET (Snowflake)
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
- its full name: `function[name=ADD type=INT position=[query_depth=0 query_width=0 statement=0 select=0]]`

Each of the numbers inside the `position` structure define a coordinate that makes it unique within a single query and across many queries. For more information, see [Context classes](sqlleaf/models/context.py).

### Node types
There are currently 20+ node types. These include `ColumnNode`, `LiteralNode`, and `FunctionNode`. For the full list, see [Node types](sqlleaf/models/node/__init__.py).

## Limitations
- Many of the dialects are incomplete. Postgres, PL/pgSQL, MySQL, Redshift and Athena have been mapped out extensively, but most of the dialects do not have their own specific features parsed into graphs yet.
- sqlleaf does not yet support data deletion. Statements like `DELETE`, `TRUNCATE` or `DROP TABLE` currently have no effect. They will in the future.
