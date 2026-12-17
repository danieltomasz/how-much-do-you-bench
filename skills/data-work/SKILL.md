---
name: data-work
description: Recipes for any task about data, in any language or engine - queries, reports, exports, loads, migrations, models, pipelines, Airflow, Spark, and tests for business rules. Use before you read, query, fix or change data, or code that handles data.
---
# Data work

The examples use DuckDB and Python. The rules hold for every engine and
language: Spark, Polars, Postgres, Airflow, Java, Scala, Go, JavaScript. Fix the
project in its own language. `duckdb` is still handy to inspect its files.

## Look at all the data first

```bash
duckdb f.duckdb "SHOW ALL TABLES"
duckdb f.duckdb "SUMMARIZE my_table"        # type, min, max, null % of every column
duckdb -c "SUMMARIZE FROM 'file.csv'"       # parquet and json work too
# duplicate keys
duckdb f.duckdb "SELECT id, count(*) FROM my_table GROUP BY id HAVING count(*) > 1"
# formats in a text column; the rare ones break your code
duckdb f.duckdb "SELECT regexp_replace(regexp_replace(col,'[0-9]','9','g'),'[A-Za-z]+','a','g') AS shape, count(*) AS n, min(col) AS example FROM my_table GROUP BY 1 ORDER BY 2"
```

## Usual causes of wrong numbers

- A join multiplies rows. Know what one row means in each table, and count rows
  before and after each join. Many rows per key can be right, such as order
  lines. Sum them, or pick one, only when the rules say so.
- `NOT IN` with a NULL in the list returns nothing. Use `NOT EXISTS`.
- A filter in `WHERE` on the right side of a `LEFT JOIN` drops rows. Put it in `ON`.
- Latest row per key: `row_number() OVER (PARTITION BY key ORDER BY changed_at DESC, tie_breaker)`.
- Value valid on a date: `start <= d AND d < next_start`. Check dates before the
  first start, and two starts on one day.
- Time zones: find the zone of the source and the zone of the report. Convert
  with the named zone of each place (`Area/City`). A fixed offset is wrong half the year.
  A local day can have 23 or 25 hours and lies in two UTC days: read both.
- Incremental loads miss late rows and ties. Merge on a unique key.
- The code uses today's date where it should use its parameter.

## Money and other totals

- Find the definition in the docs and turn each sentence into a line of the query:
  what counts, which date, tax, currency, sign, which statuses are out.
- Two child tables on one parent (lines and refunds) multiply each other. Sum each
  one to one row per parent first, or `UNION ALL` them as plus and minus rows.
- A refund or correction has its own date. A month with only refunds needs a row too.
- Rate or price of a day: the last one on or before it. Look for gaps and weekends.
- Use decimals, and round once, at the end.
- Prove it: compute the total a second way, straight from the raw tables, per group.

## Change stored data

1. `cp f.duckdb /tmp/before.duckdb`. The live table is the truth, not the file
   it was first loaded from. Never run a load or reset script on it.
2. Use one transaction. Keep keys, NOT NULL, defaults and column order.
3. Values that do not parse must not become NULL silently. Find them:
   `WHERE try_cast(col AS DATE) IS NULL AND col IS NOT NULL`.
4. A second run must change nothing: check the state before you act.
5. Compare in both directions. Both counts must be 0:
   ```bash
   duckdb f.duckdb "ATTACH '/tmp/before.duckdb' AS b (READ_ONLY);
     SELECT count(*) AS lost  FROM (SELECT id, name FROM b.t EXCEPT ALL SELECT id, name FROM t);
     SELECT count(*) AS added FROM (SELECT id, name FROM t EXCEPT ALL SELECT id, name FROM b.t)"
   ```

## Write files

A crash must never leave half a file. Write beside the target, then rename. The
temporary name must not match what readers look for, such as `*.csv`. Every
language has a rename that does this; here in Python:

```python
tmp = path.with_name("." + path.name + ".tmp")
with tmp.open("w", newline="") as fh:
    ...
os.replace(tmp, path)
```

## Slow jobs

Measure first and find what takes the time. Read only the files, partitions and
columns you need. Then check that the output is still exactly the same: rows,
types, order, NULLs, empty input.

## Spark

- Skew: count rows per key first, and count NULL keys. Never hard-code the hot key.
- Aggregate before the join when you can. `groupBy().agg()` combines per partition,
  `groupByKey`, `collect_list` and windows do not. An average is a sum and a count.
- Small other side: `broadcast`, unless the task says it is too large.
- Otherwise salt: add `pmod(xxhash64(<row id>), N)` to the big side, copy the small
  side N times with `explode(sequence(0, N-1))`, join on key and salt, drop the salt.
  Do not use `rand()`: a retried task gives other rows. Do not salt a full or right
  join: unmatched copies come out N times.
- NULL keys never match. Split them off, or give each a random salt.
- Adaptive skew join only acts on partitions above 256 MB, so it proves nothing on a sample.
- Prove it with rows per partition: `df.groupBy(F.spark_partition_id()).count()`.
- Use `local[2]`. Starting Spark is slow: do several checks in one script.

## Airflow

- `airflow version` first. Every airflow command takes many seconds. Do not start a
  scheduler. Check with `python dags/x.py` and
  `python -c "from airflow.models.dagbag import DagBag; print(DagBag('dags', include_examples=False).import_errors)"`.
- Nothing slow at the top of a DAG file: no queries, requests, `Variable.get` or
  heavy imports. Put them in the task.
- Use the run's own date (`ds`, `data_interval_start`), never now().
- Assets (Airflow 3: `from airflow.sdk import Asset`; 2.x: `Dataset`):
  `outlets=[a]` on the task that finishes the data, `schedule=[a, b]` on the reader
  waits for both, `a | b` for one of them. Both sides need the same URI.
- A run started by assets has no `ds`, `logical_date` or data interval in Airflow 3.
  Send the day along: the producer sets `outlet_events[a].extra = {"day": ds}`, the
  reader loops over `triggering_asset_events[a]` and reads `event.extra["day"]`. One
  run can hold several events per asset: handle every day.
- Keep dag ids, task ids and the producers' schedules.

## Tests for rules

- Number every rule in the docs, also those in half a sentence. Write for each rule:
  the last value that is allowed, the first that is not, and both sides of "or".
- A bad example breaks one rule only. The rest is valid, or another check catches it first.
- Combinations: two groups that are wrong alone but right together, unsorted input,
  more than one item, input that must not change.
- Test only what the docs promise, through the public function. Do not test the text
  of messages. Another correct version must pass too.
- Prove it: copy the project to /tmp, break one rule at a time in the code (`<` to
  `<=`, remove a check) with a script, and see the tests fail every time.
- Do not change the code under test.

## dbt

- History (SCD2): compare with `IS DISTINCT FROM`. Close a row where the next starts.
  A to B to A is three rows. A second run adds nothing.
- Turn every sentence of every description into a test, for columns and for
  whole models: one row per key, never empty, allowed values, ranges, parent
  exists, nothing missing (no gap in days, months or numbers).
- `unique` and `relationships` ignore NULL. Add `not_null` where a value must be there.
- What generic tests cannot say goes in `tests/<name>.sql`, a query that
  returns the bad rows.
- Break each rule on a copy of the project in /tmp and see `dbt build` fail.
