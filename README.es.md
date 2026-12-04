# envdb (antes zed-db)

> English: [README.md](README.md). Además del visor, envdb incluye un **servidor MCP** (`envdb mcp`)
> para que el Agente de Zed (o Claude Code, Cursor…) consulte tus bases de datos del `.env`;
> la extensión de Zed está en `zed-extension/`.

Abre la base de datos de cualquier proyecto **dentro de Zed** con un atajo.
Lee el `.env` del proyecto, detecta el tipo de base de datos y abre un visor de tablas
en el panel de terminal de abajo de Zed (el de Ctrl+J).

## Uso

1. Abre en Zed una carpeta que tenga `.env` y pulsa **Ctrl+Alt+D**. Lo primero que ves es la
   lista de **bases de datos disponibles**: las de cada `.env*` (`DATABASE_URL`, cualquier `*_URL`
   que apunte a una BD, `DB_*`, `PG*`, `MYSQL_*`), los archivos `.db/.sqlite` del proyecto y, en
   servidores Postgres/MySQL, las demás bases de ese servidor. Elige una con clic o Enter.
   Dentro del visor, `b` vuelve a esta lista.
2. **Clic en una tabla** (columna izquierda) para ver sus filas. Arriba puedes buscar tablas por nombre.
3. **Clic en el título de una columna** (🔍) para filtrar por ella:
   - texto → contiene (sin distinguir mayúsculas)
   - en columnas numéricas, `42` → igual a 42
   - también `=valor`, `>100`, `<=5`, `!=3`, `null`, `!null`
   - Enter cierra la barra; ✕ quita ese filtro; `x` quita todos.
4. **Doble clic en una celda** (o Enter / `e`) para ver el valor completo, **copiarlo** o **reemplazarlo**
   (Guardar o Ctrl+S, o "Poner NULL"). Las vistas y tablas sin clave primaria son de solo lectura.
5. Otras teclas: `c` copia la celda, `n`/`p` página siguiente/anterior (500 filas), `r` recarga,
   `b` vuelve a la lista de bases, `q` sale.
6. **Editor SQL** (`s`): se abre encima de la tabla, con resaltado de sintaxis. **F5** o **Ctrl+R**
   (o el botón ▶) ejecuta todo, o solo el texto seleccionado. Los resultados salen en la misma tabla,
   con paginación 10/25/50, filtros 🔍 y doble clic para copiar. Si la consulta es un `SELECT` de una
   sola tabla que incluye su clave primaria, también puedes editar las celdas.
   `UPDATE`/`INSERT`/`DELETE`/`CREATE` muestran las filas afectadas. Esc vuelve a la tabla.
Prueba: abre la carpeta `demo/`: aparecen `tienda.db` (clientes, productos, pedidos) y `blog.db` (autores, artículos, comentarios).

Desde una terminal: `zed-db` (carpeta actual), `zed-db ruta`, `zed-db --direct` (salta la lista), `zed-db --sql` (harlequin), `zed-db --print`.

## Qué entiende del `.env`

| Variables | Ejemplo |
|---|---|
| `DATABASE_URL`, `DB_URL`, `POSTGRES_URL`, `MYSQL_URL`… | `postgresql://u:clave@localhost:5432/bd`, `mysql://…`, `sqlite:///app.db`, `file:./dev.db` (Prisma) |
| Laravel | `DB_CONNECTION=pgsql\|mysql\|sqlite`, `DB_HOST`, `DB_PORT`, `DB_DATABASE`, `DB_USERNAME`, `DB_PASSWORD` |
| Postgres / MySQL clásicas | `PGHOST`, `PGUSER`… / `MYSQL_HOST`, `MYSQL_USER`… |

Busca `.env`, `.env.local`, `.env.development` en la carpeta del proyecto o en sus padres.
Soporta PostgreSQL, MySQL/MariaDB y SQLite.

## Archivos

- `zeddb/` — el programa (Python + Textual): `config.py` lee el `.env`, `db.py` habla con la BD, `app.py` es el visor. Instalado con `uv tool install -e .` (los cambios en el código se aplican al momento).
- `zed-config/tasks.json`, `zed-config/keymap.json` — copias de lo instalado en `~/.config/zed/`.
- `install.sh` — reinstala todo en otra máquina (sin sudo; necesita `uv`).
- `demo/` — `.env` + `tienda.db` de ejemplo.

## Notas

- La contraseña de Postgres se pasa por `PGPASSWORD` (no se ve en `ps`); en MySQL va como argumento.
- Si Ctrl+Alt+D choca con otro atajo, cámbialo en `~/.config/zed/keymap.json`.
