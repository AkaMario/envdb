"""MCP server: exposes the databases found in a project's .env to AI agents.

Run with `envdb mcp` (stdio transport). Read-only by default: connections are
opened in read-only mode and `run_query` refuses anything that is not a query.
Set ENVDB_ALLOW_WRITES=1 to also expose `execute_statement`.

Environment variables:
  ENVDB_PROJECT        project folder to scan (default: ZED_WORKTREE_ROOT or the cwd)
  ENVDB_ALLOW_WRITES   1/true to enable `execute_statement`
  ENVDB_MAX_ROWS       hard cap on rows returned by one call (default 500)
"""
from __future__ import annotations

import base64
import datetime as dt
import decimal
import os
import re
import sqlite3
import uuid
from pathlib import Path
from typing import Any

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp_types import ToolAnnotations

from . import __version__, config
from .db import Table, connect

TRUTHY = {"1", "true", "yes", "on"}
ALLOW_WRITES = os.environ.get("ENVDB_ALLOW_WRITES", "").strip().lower() in TRUTHY
MAX_ROWS = int(os.environ.get("ENVDB_MAX_ROWS", "500") or 500)
MAX_CELL = 2000  # characters per text cell before truncating

INSTRUCTIONS = """\
envdb gives you access to the databases configured in the current project's .env files
(DATABASE_URL, *_URL, DB_* (Laravel), PG*, MYSQL_*) and to SQLite files inside the project.
Supports PostgreSQL, MySQL/MariaDB and SQLite.

Typical flow: list_databases -> list_tables -> describe_table -> query_table or run_query.
Pass `database` as the name shown by list_databases (or its index). When the project has a
single database you can omit it. Credentials are never returned.
run_query is read-only. Writes are only possible through execute_statement, which exists
only if the user enabled ENVDB_ALLOW_WRITES."""

server = MCPServer(name="envdb", title="envdb", version=__version__, instructions=INSTRUCTIONS)


# --------------------------------------------------------------------------- helpers
class ToolFailure(Exception):
    pass


def _project_root(project_path: str | None) -> Path:
    start = (project_path or os.environ.get("ENVDB_PROJECT") or os.environ.get("ZED_WORKTREE_ROOT")
             or os.getcwd())
    p = Path(os.path.expanduser(start)).resolve()
    if not p.exists():
        raise ToolFailure(f"project path does not exist: {p}")
    return p


def _candidates(project_path: str | None):
    try:
        root, items = config.candidates(_project_root(project_path))
    except SystemExit as e:  # config.die() calls sys.exit
        raise ToolFailure(str(e.code)) from None
    return root, items


def _pick(database: str | None, project_path: str | None):
    root, items = _candidates(project_path)
    if not items:
        raise ToolFailure(
            f"no databases found in {root}: add DATABASE_URL (or DB_*, PG*, MYSQL_*) to a .env file, "
            "or pass project_path pointing to the project folder")
    if database is None or str(database).strip() == "":
        if len(items) == 1:
            return items[0]
        # prefer the main .env connection
        return items[0]
    key = str(database).strip()
    if key.isdigit() and int(key) < len(items):
        return items[int(key)]
    for it in items:
        if it[0] == key:
            return it
    for it in items:
        if key.lower() in it[0].lower() or key.lower() in it[1].lower():
            return it
    names = ", ".join(f"{i}: {it[0]}" for i, it in enumerate(items))
    raise ToolFailure(f"unknown database '{database}'. Available: {names}")


def _open(database: str | None, project_path: str | None, *, write: bool = False,
          database_name: str | None = None):
    label, source, c = _pick(database, project_path)
    c = dict(c)
    if database_name:
        if c["kind"] == "sqlite":
            raise ToolFailure("database_name only applies to PostgreSQL/MySQL servers")
        c["database"] = database_name
    try:
        if c["kind"] == "sqlite":
            path = Path(c["path"])
            if not path.exists():
                raise ToolFailure(f"SQLite file not found: {path}")
            if write:
                db = connect(c)
            else:
                from .db import SQLiteDB
                conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True, check_same_thread=False)
                conn.execute("PRAGMA query_only = ON")
                db = SQLiteDB(conn)
        else:
            db = connect(c)
            if not write:
                if c["kind"] == "postgres":
                    db.execute("SET SESSION CHARACTERISTICS AS TRANSACTION READ ONLY")
                    db.conn.commit()
                else:
                    db.execute("SET SESSION TRANSACTION READ ONLY")
    except ToolFailure:
        raise
    except Exception as e:
        raise ToolFailure(f"could not connect to {label} ({c['kind']}): {e}") from None
    return label, c, db


def _cell(v: Any) -> Any:
    if v is None or isinstance(v, (bool, int, float)):
        return v
    if isinstance(v, decimal.Decimal):
        return str(v)
    if isinstance(v, (dt.date, dt.datetime, dt.time)):
        return v.isoformat()
    if isinstance(v, dt.timedelta):
        return str(v)
    if isinstance(v, uuid.UUID):
        return str(v)
    if isinstance(v, (bytes, bytearray, memoryview)):
        b = bytes(v)
        if len(b) > 64:
            return f"<{len(b)} bytes>"
        return "base64:" + base64.b64encode(b).decode()
    if isinstance(v, (list, tuple)):
        return [_cell(x) for x in v]
    if isinstance(v, dict):
        return {str(k): _cell(x) for k, x in v.items()}
    s = str(v)
    return s if len(s) <= MAX_CELL else s[:MAX_CELL] + f"… (+{len(s) - MAX_CELL} chars)"


def _rows(cols, rows):
    return [{c: _cell(v) for c, v in zip(cols, r)} for r in rows]


def _find_table(db, name: str) -> Table:
    tables = db.tables()
    for t in tables:
        if t.name == name:
            return t
    for t in tables:
        if t.name.lower() == name.lower() or t.name.split(".")[-1].lower() == name.lower():
            return t
    raise ToolFailure(f"table '{name}' not found. Tables: {', '.join(t.name for t in tables[:80])}")


def _columns(db, t: Table) -> list[dict]:
    if db.kind == "sqlite":
        info = db.execute(f"PRAGMA table_info({t.ident})").fetchall()
        fks = {r[3]: f"{r[2]}.{r[4]}" for r in db.execute(f"PRAGMA foreign_key_list({t.ident})").fetchall()}
        return [{"name": r[1], "type": r[2] or "", "nullable": not r[3], "default": _cell(r[4]),
                 "primary_key": bool(r[5]), **({"references": fks[r[1]]} if r[1] in fks else {})}
                for r in info]
    if db.kind == "postgres":
        schema, raw = getattr(t, "schema", "public"), getattr(t, "raw", t.name)
        rows = db.execute(
            "SELECT column_name, data_type, is_nullable, column_default FROM information_schema.columns "
            "WHERE table_schema = %s AND table_name = %s ORDER BY ordinal_position", (schema, raw)).fetchall()
        fks = dict(db.execute(
            "SELECT kcu.column_name, ccu.table_name || '.' || ccu.column_name "
            "FROM information_schema.table_constraints tc "
            "JOIN information_schema.key_column_usage kcu ON tc.constraint_name = kcu.constraint_name "
            " AND tc.table_schema = kcu.table_schema "
            "JOIN information_schema.constraint_column_usage ccu ON ccu.constraint_name = tc.constraint_name "
            " AND ccu.table_schema = tc.table_schema "
            "WHERE tc.constraint_type = 'FOREIGN KEY' AND tc.table_schema = %s AND tc.table_name = %s",
            (schema, raw)).fetchall())
        db.conn.commit()
    else:
        rows = db.execute(
            "SELECT column_name, column_type, is_nullable, column_default FROM information_schema.columns "
            "WHERE table_schema = DATABASE() AND table_name = %s ORDER BY ordinal_position", (t.name,)).fetchall()
        fks = dict(db.execute(
            "SELECT column_name, CONCAT(referenced_table_name, '.', referenced_column_name) "
            "FROM information_schema.key_column_usage WHERE table_schema = DATABASE() AND table_name = %s "
            "AND referenced_table_name IS NOT NULL", (t.name,)).fetchall())
    pk = set(db.primary_key(t))
    return [{"name": r[0], "type": _cell(r[1]), "nullable": r[2] == "YES", "default": _cell(r[3]),
             "primary_key": r[0] in pk, **({"references": fks[r[0]]} if r[0] in fks else {})}
            for r in rows]


_COMMENTS = re.compile(r"(--[^\n]*|/\*.*?\*/)", re.S)
READ_PREFIXES = ("select", "with", "explain", "show", "describe", "desc", "pragma", "values", "table")


def _is_read_only(sql: str) -> bool:
    body = _COMMENTS.sub(" ", sql).strip().rstrip(";").strip()
    if not body or ";" in body:  # one statement only
        return False
    if re.search(r"\binto\s+(outfile|dumpfile)\b|\blo_(export|import)\b|\bload_extension\b", body, re.I):
        return False
    first = body.split(None, 1)[0].lower()
    if first == "pragma":
        return "=" not in body
    return first in READ_PREFIXES


def _run(fn):
    try:
        return fn()
    except ToolFailure as e:
        raise ToolError(str(e)) from None


# --------------------------------------------------------------------------- tools
RO = ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False)


@server.tool(annotations=RO)
def list_databases(project_path: str | None = None, include_server_databases: bool = False) -> dict:
    """List the databases configured for the project: every connection found in .env files
    (.env, .env.local, .env.development, ...) plus SQLite files in the project.

    Args:
        project_path: project folder (defaults to the folder the server was started in).
        include_server_databases: also list the other databases on each PostgreSQL/MySQL server.
    """
    def go():
        root, items = _candidates(project_path)
        out = []
        for i, (label, source, c) in enumerate(items):
            d = {"index": i, "name": label, "kind": c["kind"], "source": source,
                 "connection": config.describe(c)}
            if include_server_databases and c["kind"] != "sqlite":
                from .db import list_databases as server_dbs
                try:
                    d["server_databases"] = server_dbs(c)
                except Exception as e:
                    d["server_databases_error"] = str(e)
            out.append(d)
        return {"project": str(root), "databases": out, "writes_enabled": ALLOW_WRITES}
    return _run(go)


@server.tool(annotations=RO)
def list_tables(database: str | None = None, project_path: str | None = None,
                database_name: str | None = None, with_row_counts: bool = False) -> dict:
    """List tables and views of a database.

    Args:
        database: name or index from list_databases (optional when there is only one).
        project_path: project folder (optional).
        database_name: another database on the same PostgreSQL/MySQL server.
        with_row_counts: include an exact row count per table (slower on big databases).
    """
    def go():
        label, c, db = _open(database, project_path, database_name=database_name)
        try:
            out = []
            for t in db.tables():
                d = {"name": t.name, "type": "view" if t.is_view else "table"}
                if with_row_counts:
                    try:
                        d["rows"] = db.execute(f"SELECT COUNT(*) FROM {t.ident}").fetchone()[0]
                    except Exception as e:
                        d["rows_error"] = str(e)
                out.append(d)
            return {"database": label, "kind": c["kind"], "tables": out}
        finally:
            db.close()
    return _run(go)


@server.tool(annotations=RO)
def describe_table(table: str, database: str | None = None, project_path: str | None = None,
                   database_name: str | None = None) -> dict:
    """Describe a table: columns with type, nullability, default, primary key and foreign keys,
    plus the total row count.

    Args:
        table: table name as shown by list_tables (schema.table for non-public Postgres schemas).
        database: name or index from list_databases (optional when there is only one).
        project_path: project folder (optional).
        database_name: another database on the same PostgreSQL/MySQL server.
    """
    def go():
        label, c, db = _open(database, project_path, database_name=database_name)
        try:
            t = _find_table(db, table)
            cols = _columns(db, t)
            total = db.execute(f"SELECT COUNT(*) FROM {t.ident}").fetchone()[0]
            return {"database": label, "table": t.name, "type": "view" if t.is_view else "table",
                    "row_count": total, "columns": cols}
        finally:
            db.close()
    return _run(go)


@server.tool(annotations=RO)
def query_table(table: str, database: str | None = None, filters: dict[str, str] | None = None,
                order_by: str | None = None, descending: bool = False, limit: int = 25, page: int = 1,
                project_path: str | None = None, database_name: str | None = None) -> dict:
    """Read rows from a table with pagination and simple column filters (no SQL needed).

    Filter syntax per column (same as the envdb viewer): plain text = contains (case-insensitive);
    on numeric columns `42` = equals; also `=value`, `>100`, `<=5`, `!=3`, `null`, `!null`.

    Args:
        table: table name from list_tables.
        database: name or index from list_databases (optional when there is only one).
        filters: {column: filter}.
        order_by: column to sort by (default: primary key).
        descending: sort descending.
        limit: rows per page (10, 25, 50... up to the server cap).
        page: 1-based page number.
        project_path: project folder (optional).
        database_name: another database on the same PostgreSQL/MySQL server.
    """
    def go():
        lim = max(1, min(int(limit), MAX_ROWS))
        pg = max(1, int(page))
        label, c, db = _open(database, project_path, database_name=database_name)
        try:
            t = _find_table(db, table)
            colinfo = _columns(db, t)
            names = [ci["name"] for ci in colinfo]
            numeric = {ci["name"] for ci in colinfo if re.search(
                r"int|num|dec|real|float|double|serial|money", str(ci["type"]).lower())}
            flt = dict(filters or {})
            unknown = [k for k in flt if k not in names]
            if unknown:
                raise ToolFailure(f"unknown column(s) {unknown}. Columns: {names}")
            order = None
            if order_by:
                if order_by not in names:
                    raise ToolFailure(f"unknown column '{order_by}'. Columns: {names}")
                order = [db.q(order_by) + (" DESC" if descending else "")]
            cols, rows, total = db.fetch(t, flt, numeric, lim, (pg - 1) * lim, count=True, order=order)
            cols_out = [x for x in cols if x != "__rowid__"]
            rows = [[v for x, v in zip(cols, r) if x != "__rowid__"] for r in rows]
            pages = max(1, -(-total // lim)) if total is not None else None
            return {"database": label, "table": t.name, "page": pg, "page_size": lim, "total_rows": total,
                    "total_pages": pages, "columns": cols_out, "rows": _rows(cols_out, rows)}
        finally:
            db.close()
    return _run(go)


@server.tool(annotations=RO)
def run_query(sql: str, database: str | None = None, max_rows: int = 100,
              project_path: str | None = None, database_name: str | None = None) -> dict:
    """Run one read-only SQL statement (SELECT / WITH / EXPLAIN / SHOW / PRAGMA) and return the rows.
    The connection itself is opened read-only, so writes are rejected by the database too.

    Args:
        sql: a single SQL statement in the database's dialect.
        database: name or index from list_databases (optional when there is only one).
        max_rows: maximum rows to return (capped by ENVDB_MAX_ROWS, default 500).
        project_path: project folder (optional).
        database_name: another database on the same PostgreSQL/MySQL server.
    """
    def go():
        if not _is_read_only(sql):
            hint = (" Use execute_statement for writes." if ALLOW_WRITES else
                    " Writes are disabled; the user can enable them with ENVDB_ALLOW_WRITES=1.")
            raise ToolFailure("run_query only accepts a single read-only statement "
                              "(SELECT, WITH, EXPLAIN, SHOW, PRAGMA)." + hint)
        lim = max(1, min(int(max_rows), MAX_ROWS))
        label, c, db = _open(database, project_path, database_name=database_name)
        try:
            cur = db.execute(sql)
            if not cur.description:
                return {"database": label, "columns": [], "rows": []}
            cols = [d[0] for d in cur.description]
            rows = cur.fetchmany(lim + 1)
            truncated = len(rows) > lim
            rows = rows[:lim]
            try:
                db.conn.rollback()
            except Exception:
                pass
            return {"database": label, "columns": cols, "rows": _rows(cols, rows),
                    "row_count": len(rows), "truncated": truncated}
        except ToolFailure:
            raise
        except Exception as e:
            raise ToolFailure(f"SQL error: {e}") from None
        finally:
            db.close()
    return _run(go)


def execute_statement(sql: str, database: str | None = None, project_path: str | None = None,
                      database_name: str | None = None) -> dict:
    """Execute one statement that modifies data or schema (INSERT, UPDATE, DELETE, CREATE, ALTER...)
    and commit it. Only available because the user enabled ENVDB_ALLOW_WRITES. Always show the user
    the exact statement and get confirmation before calling this.

    Args:
        sql: a single SQL statement.
        database: name or index from list_databases (optional when there is only one).
        project_path: project folder (optional).
        database_name: another database on the same PostgreSQL/MySQL server.
    """
    def go():
        body = _COMMENTS.sub(" ", sql).strip().rstrip(";")
        if ";" in body:
            raise ToolFailure("execute_statement runs exactly one statement at a time")
        label, c, db = _open(database, project_path, write=True, database_name=database_name)
        try:
            cols, res = db.run(sql)
            if cols is not None:
                return {"database": label, "columns": cols, "rows": _rows(cols, res[:MAX_ROWS])}
            return {"database": label, "rows_affected": res, "committed": True}
        except Exception as e:
            raise ToolFailure(f"SQL error (rolled back): {e}") from None
        finally:
            db.close()
    return _run(go)


if ALLOW_WRITES:
    server.tool(annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=True,
                                            idempotentHint=False, openWorldHint=False))(execute_statement)


def main():
    import sys
    print(f"envdb {__version__}: cwd={os.getcwd()} project={os.environ.get('ENVDB_PROJECT', '-')} "
          f"writes={'on' if ALLOW_WRITES else 'off'}", file=sys.stderr)
    server.run("stdio")


if __name__ == "__main__":
    main()
