"""Detección de la conexión a partir del .env del proyecto.

Uso:  zed-db [carpeta_del_proyecto] [--print]
  Busca .env, .env.local y .env.development en la carpeta (o en sus padres),
  detecta la conexión y lanza harlequin con el adaptador correcto.
  --print  muestra qué se detectó (sin contraseña) y no abre nada.

Variables reconocidas (en este orden):
  DATABASE_URL, DB_URL, DATABASE_URI, POSTGRES_URL, POSTGRES_PRISMA_URL,
  MYSQL_URL, SQLITE_URL, SQLITE_PATH, SQLITE_DB
  DB_CONNECTION + DB_HOST/DB_PORT/DB_DATABASE/DB_USERNAME/DB_PASSWORD (Laravel)
  PGHOST/PGPORT/PGUSER/PGPASSWORD/PGDATABASE
  MYSQL_HOST/MYSQL_PORT/MYSQL_USER/MYSQL_PASSWORD/MYSQL_DATABASE
"""
import os
import shutil
import sys
from pathlib import Path
from urllib.parse import unquote, urlsplit

ENV_FILES = [".env", ".env.local", ".env.development", ".env.development.local"]
URL_KEYS = ["DATABASE_URL", "DB_URL", "DATABASE_URI", "POSTGRES_URL",
            "POSTGRES_PRISMA_URL", "MYSQL_URL", "SQLITE_URL"]


def die(msg):
    print(f"zed-db: {msg}", file=sys.stderr)
    sys.exit(1)


def parse_env(path):
    env = {}
    for raw in path.read_text(errors="replace").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        if line.startswith("export "):
            line = line[7:]
        key, val = line.split("=", 1)
        key, val = key.strip(), val.strip()
        if val[:1] in ("'", '"') and val.endswith(val[0]) and len(val) >= 2:
            val = val[1:-1]
        elif " #" in val:
            val = val.split(" #", 1)[0].rstrip()
        env[key] = val
    # expansión simple de ${VAR}
    for k, v in env.items():
        for k2, v2 in env.items():
            v = v.replace("${" + k2 + "}", v2)
        env[k] = v
    return env


def find_root(start):
    p = Path(start).resolve()
    for d in [p, *p.parents]:
        if any((d / f).is_file() for f in ENV_FILES):
            return d
    return None


def load(root):
    env = {}
    for f in ENV_FILES:
        if (root / f).is_file():
            env.update(parse_env(root / f))
    return env


def sqlite_path(root, value):
    value = value.removeprefix("file:")
    p = Path(os.path.expanduser(value))
    if not p.is_absolute():
        cands = [root / p, root / "prisma" / p]  # Prisma resuelve junto a schema.prisma
        p = next((c for c in cands if c.exists()), cands[0])
    return p


def from_url(root, url):
    u = urlsplit(url)
    scheme = u.scheme.split("+")[0].lower()
    if scheme in ("postgres", "postgresql", "pg"):
        kind = "postgres"
    elif scheme in ("mysql", "mariadb", "mysql2"):
        kind = "mysql"
    elif scheme in ("sqlite", "sqlite3", "file"):
        # sqlite:///rel.db  sqlite:////abs.db  file:./dev.db
        path = url.split(":", 1)[1]
        if path.startswith("///"):
            path = path[3:] if not path.startswith("////") else path[3:]
        elif path.startswith("//"):
            path = path[2:]
        return {"kind": "sqlite", "path": sqlite_path(root, path.split("?")[0])}
    else:
        die(f"esquema de URL no soportado: '{scheme}'")
    return {
        "kind": kind,
        "host": u.hostname or "localhost",
        "port": str(u.port) if u.port else None,
        "user": unquote(u.username) if u.username else None,
        "password": unquote(u.password) if u.password else None,
        "database": unquote(u.path.lstrip("/")) or None,
    }


def detect(root, env):
    for k in URL_KEYS:
        if env.get(k):
            return k, from_url(root, env[k])
    for k in ("SQLITE_PATH", "SQLITE_DB"):
        if env.get(k):
            return k, {"kind": "sqlite", "path": sqlite_path(root, env[k])}
    conn = env.get("DB_CONNECTION", "").lower()
    if conn:
        if conn == "sqlite":
            db = env.get("DB_DATABASE") or "database/database.sqlite"
            return "DB_CONNECTION", {"kind": "sqlite", "path": sqlite_path(root, db)}
        kind = {"pgsql": "postgres", "postgres": "postgres", "postgresql": "postgres",
                "mysql": "mysql", "mariadb": "mysql"}.get(conn)
        if not kind:
            die(f"DB_CONNECTION='{conn}' no soportado")
        return "DB_CONNECTION", {
            "kind": kind, "host": env.get("DB_HOST", "localhost"),
            "port": env.get("DB_PORT"), "user": env.get("DB_USERNAME") or env.get("DB_USER"),
            "password": env.get("DB_PASSWORD"), "database": env.get("DB_DATABASE"),
        }
    if env.get("PGHOST") or env.get("PGDATABASE"):
        return "PG*", {"kind": "postgres", "host": env.get("PGHOST", "localhost"),
                       "port": env.get("PGPORT"), "user": env.get("PGUSER"),
                       "password": env.get("PGPASSWORD"), "database": env.get("PGDATABASE")}
    if env.get("MYSQL_HOST") or env.get("MYSQL_DATABASE"):
        return "MYSQL_*", {"kind": "mysql", "host": env.get("MYSQL_HOST", "localhost"),
                           "port": env.get("MYSQL_PORT"), "user": env.get("MYSQL_USER"),
                           "password": env.get("MYSQL_PASSWORD") or env.get("MYSQL_ROOT_PASSWORD"),
                           "database": env.get("MYSQL_DATABASE")}
    return None, None


def resolve(start=None):
    """Devuelve (carpeta, variable_usada, conexión) o termina con un mensaje."""
    start = start or os.environ.get("ZED_WORKTREE_ROOT") or os.getcwd()
    root = find_root(start)
    if not root:
        die(f"no encontré ningún .env en {start} ni en sus carpetas padre")
    key, c = detect(root, load(root))
    if not c:
        die(f"el .env de {root} no tiene DATABASE_URL ni variables DB_* conocidas")
    return root, key, c


def describe(c):
    return {k: str(v) for k, v in c.items() if k != "password" and v}


def harlequin_cmd(c):
    """Comando y entorno para abrir harlequin (editor SQL) con la conexión."""
    hq = shutil.which("harlequin") or os.path.expanduser("~/.local/bin/harlequin")
    if not os.path.exists(hq):
        die("harlequin no está instalado: uv tool install --python 3.12 'harlequin[postgres,mysql]'")
    env = dict(os.environ)
    if c["kind"] == "sqlite":
        return [hq, "-a", "sqlite", str(c["path"])], env
    cmd = [hq, "-a", c["kind"], "--host", c["host"]]
    db_flag = "--dbname" if c["kind"] == "postgres" else "--database"
    for opt, flag in (("port", "--port"), ("user", "--user"), ("database", db_flag)):
        if c.get(opt):
            cmd += [flag, c[opt]]
    if c.get("password"):
        if c["kind"] == "postgres":
            env["PGPASSWORD"] = c["password"]  # no aparece en `ps`
        else:
            cmd += ["--password", c["password"]]
    return cmd, env


SQLITE_EXT = {".db", ".sqlite", ".sqlite3", ".db3"}
SKIP_DIRS = {".git", "node_modules", "vendor", ".venv", "venv", "__pycache__", "target", "dist", "build", ".next"}


def detect_all(root, env):
    """Todas las conexiones que se pueden deducir de un .env (no solo la primera)."""
    found = []
    db_schemes = ("postgres", "postgresql", "mysql", "mariadb", "sqlite", "file:")
    extra = [k for k, v in env.items() if k not in URL_KEYS and k.endswith(("_URL", "_URI", "_DSN"))
             and v.split("+")[0].lower().startswith(db_schemes)]
    for k in URL_KEYS + extra:
        if env.get(k):
            try:
                found.append((k, from_url(root, env[k])))
            except SystemExit:
                pass
    rest = {k: v for k, v in env.items() if k not in URL_KEYS}
    try:
        key, c = detect(root, rest) if rest else (None, None)
    except SystemExit:
        key, c = None, None
    if c:
        found.append((key, c))
    return found


def find_sqlite_files(root, max_depth=3, limit=30):
    out = []
    root = Path(root)

    def walk(d, depth):
        try:
            entries = sorted(d.iterdir())
        except OSError:
            return
        for p in entries:
            if len(out) >= limit:
                return
            if p.is_dir():
                if depth < max_depth and p.name not in SKIP_DIRS and not p.name.startswith("."):
                    walk(p, depth + 1)
            elif p.suffix.lower() in SQLITE_EXT:
                try:
                    with open(p, "rb") as f:
                        if f.read(16) == b"SQLite format 3\x00":
                            out.append(p)
                except OSError:
                    pass

    walk(root, 0)
    return out


def candidates(start=None):
    """Lista de conexiones disponibles: [(etiqueta, origen, conexión)]."""
    start = Path(start or os.environ.get("ZED_WORKTREE_ROOT") or os.getcwd()).resolve()
    root = find_root(start) or start
    items, seen = [], set()

    def add(label, source, c):
        sig = (c["kind"], str(c.get("path") or ""), c.get("host"), c.get("port"), c.get("user"), c.get("database"))
        if sig not in seen:
            seen.add(sig)
            items.append((label, source, c))

    for f in ENV_FILES + [".env.production", ".env.test", ".env.example"]:
        p = root / f
        if p.is_file():
            for key, c in detect_all(root, parse_env(p)):
                add(conn_label(c), f"{f} · {key}", c)
    for p in find_sqlite_files(root):
        add(conn_label({"kind": "sqlite", "path": p}), "archivo SQLite", {"kind": "sqlite", "path": p})
    return root, items


def conn_label(c):
    if c["kind"] == "sqlite":
        return Path(c["path"]).name
    hp = c.get("host") or "localhost"
    if c.get("port"):
        hp += f":{c['port']}"
    return f"{c.get('database') or '(sin base)'} @ {hp}"
