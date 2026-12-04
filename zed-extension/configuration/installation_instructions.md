**envdb** lets the Agent Panel explore the databases configured in your project's `.env`
(`DATABASE_URL`, `*_URL`, Laravel `DB_*`, `PG*`, `MYSQL_*`) and SQLite files in the project.
PostgreSQL, MySQL/MariaDB and SQLite are supported.

Nothing to install: the first start downloads [uv](https://github.com/astral-sh/uv), which then fetches Python and the `envdb` package.

Tools: `list_databases`, `list_tables`, `describe_table`, `query_table` (paginated, with filters) and `run_query` (read-only SQL).

Optional settings:

- `allow_writes`: `true` adds `execute_statement` for INSERT/UPDATE/DELETE/DDL. Off by default.
- `project_path`: folder to scan if it is not the one Zed opened.
- `max_rows`: cap on rows per call (default 500).
