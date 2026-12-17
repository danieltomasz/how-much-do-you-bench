---
name: data-work
description: Recipes for any task about data, in any language or engine - queries, reports, exports, loads, migrations, models, pipelines, streams. Use before you read, query, fix or change data, or code that handles data.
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

- A join multiplies rows. Count rows before and after each join. Reduce the
  "many" side to one row per key first.
- `NOT IN` with a NULL in the list returns nothing. Use `NOT EXISTS`.
- A filter in `WHERE` on the right side of a `LEFT JOIN` drops rows. Put it in `ON`.
- Latest row per key: `row_number() OVER (PARTITION BY key ORDER BY changed_at DESC, tie_breaker)`.
- Value valid on a date: `start <= d AND d < next_start`. Check dates before the
  first start, and two starts on one day.
- Time zones: find the zone of the source and the zone of the report. Convert
  with a named zone, such as `Europe/Brussels`. A fixed offset is wrong half the year.
- Incremental loads miss late rows and ties. Merge on a unique key.
- The code uses today's date where it should use its parameter.

## Change stored data

1. `cp f.duckdb /tmp/before.duckdb`. The live table is the truth, not the file
   it was first loaded from. Never run a load or reset script on it.
2. Use one transaction. Keep keys, NOT NULL, defaults and column order.
3. Values that do not parse must not become NULL silently. Find them:
   `WHERE try_cast(col AS DATE) IS NULL AND col IS NOT NULL`.
4. A second run must change nothing: check the state before you act.
5. Compare in both directions. Both counts must be 0:
   ```bash
   duckdb f.duckdb "ATTACH '/tmp/before.duckdb' AS b (READ_ONLY); SELECT count(*) FROM (SELECT id, name FROM b.t EXCEPT ALL SELECT id, name FROM t)"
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

## dbt

- Turn every sentence of every description into a test, for columns and for
  whole models: one row per key, never empty, allowed values, ranges, parent
  exists, nothing missing (no gap in days, months or numbers).
- `unique` and `relationships` ignore NULL. Add `not_null`.
- What generic tests cannot say goes in `tests/<name>.sql`, a query that
  returns the bad rows.
- Break each rule on a copy of the project in /tmp and see `dbt build` fail.
