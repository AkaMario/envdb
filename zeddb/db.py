"""Acceso a SQLite, PostgreSQL y MySQL/MariaDB con una interfaz común."""
from __future__ import annotations

import sqlite3
from dataclasses import dataclass, field

OPS = (">=", "<=", "!=", "<>", "=", ">", "<")


@dataclass
class Table:
    name: str          # nombre para mostrar
    ident: str         # identificador SQL ya entrecomillado
    is_view: bool = False
    pk: list[str] | None = None  # se calcula al abrir la tabla
    use_rowid: bool = False  # SQLite sin clave primaria
    query: str | None = None  # resultado de una consulta del editor SQL
    base: "Table | None" = None  # tabla editable de la que sale la consulta


class Database:
    kind = ""
    param = "%s"

    def __init__(self, conn):
        self.conn = conn

    # --- helpers -------------------------------------------------------
    def q(self, name: str) -> str:
        return '"' + name.replace('"', '""') + '"'

    def text_cast(self, col: str) -> str:
        return f"CAST({col} AS TEXT)"

    def like(self) -> str:
        return "LIKE"

    def execute(self, sql, params=()):
        cur = self.conn.cursor()
        if params:
            cur.execute(sql, params)
        else:
            cur.execute(sql)
        return cur

    # --- metadatos -----------------------------------------------------
    def tables(self) -> list[Table]:
        raise NotImplementedError

    def primary_key(self, t: Table) -> list[str]:
        raise NotImplementedError

    # --- datos ---------------------------------------------------------
    def where(self, filters: dict[str, str], numeric: set[str]):
        parts, params = [], []
        for col, raw in filters.items():
            val = raw.strip()
            if not val:
                continue
            qc = self.q(col)
            op = next((o for o in OPS if val.startswith(o)), None)
            if val.lower() in ("null", "=null"):
                parts.append(f"{qc} IS NULL")
            elif val.lower() in ("!null", "!=null", "not null"):
                parts.append(f"{qc} IS NOT NULL")
            elif op:
                parts.append(f"{qc} {op} {self.param}")
                params.append(_coerce(val[len(op):].strip(), col in numeric))
            elif col in numeric and _is_number(val):
                parts.append(f"{qc} = {self.param}")
                params.append(_coerce(val, True))
            else:
                parts.append(f"LOWER({self.text_cast(qc)}) {self.like()} {self.param}")
                params.append(f"%{val.lower()}%")
        return (" WHERE " + " AND ".join(parts)) if parts else "", params

    def fetch(self, t: Table, filters, numeric, limit, offset, count=True, order=None):
        if t.base is not None and t.base.pk is None:
            t.base.pk = self.primary_key(t.base)
        if t.pk is None:
            t.pk = [] if t.is_view else self.primary_key(t)
            t.use_rowid = self.kind == "sqlite" and not t.is_view and not t.pk
        where, params = self.where(filters, numeric)
        total = None
        if count:
            total = self.execute(f"SELECT COUNT(*) FROM {t.ident}{where}", params).fetchone()[0]
        sel = f"rowid AS __rowid__, *" if t.use_rowid else "*"
        order_cols = order or ([self.q(c) for c in t.pk] if t.pk else (["rowid"] if t.use_rowid else []))
        order_sql = f" ORDER BY {', '.join(order_cols)}" if order_cols else ""
        cur = self.execute(
            f"SELECT {sel} FROM {t.ident}{where}{order_sql} LIMIT {int(limit)} OFFSET {int(offset)}",
            params,
        )
        cols = [d[0] for d in cur.description]
        return cols, [list(r) for r in cur.fetchall()], total

    def run(self, sql: str):
        """Ejecuta una sentencia libre. Devuelve (columnas, filas) o (None, filas_afectadas)."""
        try:
            cur = self.execute(sql)
            if cur.description:
                cols = [d[0] for d in cur.description]
                rows = [list(r) for r in cur.fetchmany(10000)]
                self.conn.commit()
                return cols, rows
            n = cur.rowcount
            self.conn.commit()
            return None, n
        except Exception:
            try:
                self.conn.rollback()
            except Exception:
                pass
            raise

    def update(self, t: Table, col: str, value, key: dict):
        conds = " AND ".join(
            ("rowid" if k == "__rowid__" else self.q(k)) + f" = {self.param}" for k in key
        )
        sql = f"UPDATE {t.ident} SET {self.q(col)} = {self.param} WHERE {conds}"
        cur = self.execute(sql, [value, *key.values()])
        n = cur.rowcount
        self.conn.commit()
        return n

    def close(self):
        try:
            self.conn.close()
        except Exception:
            pass


class SQLiteDB(Database):
    kind = "sqlite"
    param = "?"

    def tables(self):
        rows = self.execute(
            "SELECT name, type FROM sqlite_master WHERE type IN ('table','view') "
            "AND name NOT LIKE 'sqlite_%' ORDER BY type, name"
        ).fetchall()
        out = []
        for name, typ in rows:
            t = Table(name, self.q(name), typ == "view")
            out.append(t)
        return out

    def primary_key(self, t):
        info = self.execute(f"PRAGMA table_info({t.ident})").fetchall()
        return [r[1] for r in sorted(info, key=lambda r: r[5]) if r[5]]


class PostgresDB(Database):
    kind = "postgres"

    def like(self):
        return "LIKE"

    def tables(self):
        rows = self.execute(
            "SELECT table_schema, table_name, table_type FROM information_schema.tables "
            "WHERE table_schema NOT IN ('pg_catalog','information_schema') "
            "AND table_schema NOT LIKE 'pg_toast%' ORDER BY table_type, table_schema, table_name"
        ).fetchall()
        out = []
        for schema, name, typ in rows:
            shown = name if schema == "public" else f"{schema}.{name}"
            t = Table(shown, f"{self.q(schema)}.{self.q(name)}", typ == "VIEW")
            t.schema, t.raw = schema, name
            out.append(t)
        self.conn.commit()
        return out

    def primary_key(self, t):
        rows = self.execute(
            "SELECT k.column_name FROM information_schema.table_constraints c "
            "JOIN information_schema.key_column_usage k ON k.constraint_name = c.constraint_name "
            "AND k.table_schema = c.table_schema AND k.table_name = c.table_name "
            "WHERE c.constraint_type = 'PRIMARY KEY' AND c.table_schema = %s AND c.table_name = %s "
            "ORDER BY k.ordinal_position",
            (t.schema, t.raw),
        ).fetchall()
        return [r[0] for r in rows]

    def fetch(self, *a, **kw):
        try:
            return super().fetch(*a, **kw)
        finally:
            self.conn.commit()  # no dejar transacciones abiertas


class MySQLDB(Database):
    kind = "mysql"

    def q(self, name):
        return "`" + name.replace("`", "``") + "`"

    def text_cast(self, col):
        return f"CAST({col} AS CHAR)"

    def tables(self):
        rows = self.execute(
            "SELECT table_name, table_type FROM information_schema.tables "
            "WHERE table_schema = DATABASE() ORDER BY table_type, table_name"
        ).fetchall()
        out = []
        for name, typ in rows:
            t = Table(name, self.q(name), typ == "VIEW")
            out.append(t)
        return out

    def primary_key(self, t):
        rows = self.execute(
            "SELECT column_name FROM information_schema.key_column_usage "
            "WHERE table_schema = DATABASE() AND table_name = %s AND constraint_name = 'PRIMARY' "
            "ORDER BY ordinal_position",
            (t.name,),
        ).fetchall()
        return [r[0] for r in rows]

    def fetch(self, *a, **kw):
        try:
            return super().fetch(*a, **kw)
        finally:
            self.conn.commit()


def connect(c: dict) -> Database:
    kind = c["kind"]
    if kind == "sqlite":
        conn = sqlite3.connect(str(c["path"]), check_same_thread=False)
        return SQLiteDB(conn)
    if kind == "postgres":
        import psycopg

        kw = {k: c[k] for k in ("host", "port", "user", "password") if c.get(k)}
        if c.get("database"):
            kw["dbname"] = c["database"]
        return PostgresDB(psycopg.connect(connect_timeout=8, **kw))
    if kind == "mysql":
        import mysql.connector

        kw = {k: c[k] for k in ("host", "user", "password", "database") if c.get(k)}
        if c.get("port"):
            kw["port"] = int(c["port"])
        return MySQLDB(mysql.connector.connect(connection_timeout=8, **kw))
    raise ValueError(kind)


def _is_number(s: str) -> bool:
    try:
        float(s)
        return True
    except ValueError:
        return False


def _coerce(s: str, numeric: bool):
    if numeric and _is_number(s):
        f = float(s)
        return int(f) if f.is_integer() and "." not in s else f
    return s


def list_databases(c: dict) -> list[str]:
    """Bases de datos visibles en el servidor de la conexión (Postgres/MySQL)."""
    if c["kind"] == "sqlite":
        return []
    db = connect(c)
    try:
        if c["kind"] == "postgres":
            sql = ("SELECT datname FROM pg_database WHERE NOT datistemplate "
                   "AND datallowconn ORDER BY datname")
        else:
            sql = "SHOW DATABASES"
        names = [r[0] for r in db.execute(sql).fetchall()]
    finally:
        db.close()
    hidden = {"information_schema", "performance_schema", "mysql", "sys"}
    return [n for n in names if n not in hidden]
