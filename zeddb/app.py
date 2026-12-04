"""Visor de tablas para la terminal de Zed (Textual, con ratón)."""
from __future__ import annotations

import datetime
import decimal
import os
import shutil
import subprocess
import re
import threading
import time
from pathlib import Path

from rich.text import Text
from textual import on, work
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, HorizontalScroll, Vertical
from textual.screen import ModalScreen, Screen
from textual.widgets import (Button, DataTable, Footer, Input, Label, OptionList,
                             Static, TextArea)
from textual.widgets.option_list import Option

from . import config
from .db import Table, connect, list_databases

PAGE_SIZES = (10, 25, 50)
SIMPLE_SELECT = re.compile(
    r"^\s*select\s+.+?\s+from\s+([\w\"`.]+)\s*(?:(?:as\s+)?\w+\s*)?(?:(?:where|order|limit)\b.*)?$",
    re.I | re.S)


def first_word(sql: str) -> str:
    s = re.sub(r"(--[^\n]*\n?|/\*.*?\*/)", " ", sql, flags=re.S).strip()
    s = s.lstrip("(").strip()
    return s.split(None, 1)[0].lower() if s else ""


def mem_match(cols, row, filters, numeric) -> bool:
    for c, v in filters.items():
        if c not in cols:
            continue
        val, raw = row[cols.index(c)], v.strip().lower()
        if raw in ("null", "=null"):
            ok = val is None
        elif raw in ("!null", "!=null", "not null"):
            ok = val is not None
        elif raw.startswith("="):
            ok = to_text(val).lower() == raw[1:].strip()
        else:
            ok = raw in to_text(val).lower()
        if not ok:
            return False
    return True
MAX_CELL = 60
NUMERIC = (int, float, decimal.Decimal)


def to_text(v) -> str:
    if v is None:
        return ""
    if isinstance(v, (bytes, bytearray, memoryview)):
        return bytes(v).hex()
    if isinstance(v, (datetime.date, datetime.datetime, datetime.time)):
        return v.isoformat(sep=" ") if isinstance(v, datetime.datetime) else v.isoformat()
    return str(v)


def cell(v) -> Text:
    if v is None:
        return Text("NULL", style="dim italic")
    s = to_text(v).replace("\n", "⏎ ")
    if len(s) > MAX_CELL:
        s = s[: MAX_CELL - 1] + "…"
    return Text(s, justify="right" if isinstance(v, NUMERIC) and not isinstance(v, bool) else "left")


def copy_to_clipboard(app: App, text: str) -> None:
    app.copy_to_clipboard(text)  # OSC 52 (funciona en la terminal de Zed)
    for cmd in (["wl-copy"], ["xclip", "-selection", "clipboard"]):
        if shutil.which(cmd[0]) and (cmd[0] != "wl-copy" or os.environ.get("WAYLAND_DISPLAY")):
            try:
                subprocess.run(cmd, input=text.encode(), timeout=3, check=False)
                return
            except Exception:
                pass



class ScrollArrow(Static):
    """Flecha clicable para desplazar la barra de atajos."""

    def __init__(self, sym: str, step: int, **kw):
        super().__init__(sym, **kw)
        self.step = step

    def on_click(self) -> None:
        self.parent.scroll_footer(self.step)


class ShortcutBar(Horizontal):
    """Barra de atajos que se puede desplazar con la rueda o con las flechas ◀ ▶."""

    DEFAULT_CSS = """
    ShortcutBar { dock: bottom; height: 1; background: $footer-background; }
    ShortcutBar Footer { dock: none; width: 1fr; }
    ShortcutBar ScrollArrow { width: 3; content-align: center middle; text-style: bold;
                              color: $accent; background: $footer-background; }
    ShortcutBar ScrollArrow:hover { background: $accent; color: $text; }
    ShortcutBar ScrollArrow.-hidden { display: none; }
    """

    def compose(self) -> ComposeResult:
        yield ScrollArrow("◀", -1, id="fleft", classes="-hidden")
        yield Footer(compact=True)
        yield ScrollArrow("▶", 1, id="fright", classes="-hidden")

    def on_mount(self) -> None:
        self.set_interval(0.3, self.update_arrows)

    def scroll_footer(self, direction: int) -> None:
        f = self.query_one(Footer)
        f.scroll_to(x=max(0, f.scroll_x + direction * max(10, f.size.width // 2)), animate=True)

    def update_arrows(self) -> None:
        f = self.query_one(Footer)
        over = f.max_scroll_x > 0
        self.query_one("#fleft").set_class(not over or f.scroll_x <= 0, "-hidden")
        self.query_one("#fright").set_class(not over or f.scroll_x >= f.max_scroll_x, "-hidden")


class CellScreen(ModalScreen[dict | None]):
    """Ventana para ver, copiar o reemplazar el contenido de una celda."""

    BINDINGS = [
        Binding("escape", "dismiss(None)", "Cancelar"),
        Binding("ctrl+s", "save", "Guardar"),
    ]
    DEFAULT_CSS = """
    CellScreen { align: center middle; }
    #box { width: 80%; max-width: 100; height: auto; max-height: 90%;
           border: round $accent; background: $surface; padding: 0 1; }
    #box TextArea { height: auto; min-height: 3; max-height: 14; }
    #hint { color: $text-muted; }
    #buttons { height: auto; align-horizontal: right; }
    #buttons Button { margin-left: 1; min-width: 10; }
    """

    def __init__(self, title: str, value, editable: bool, why: str = ""):
        super().__init__()
        self.title_text, self.value, self.editable, self.why = title, value, editable, why

    def compose(self) -> ComposeResult:
        with Vertical(id="box"):
            yield Label(Text(self.title_text, style="bold"))
            yield TextArea(to_text(self.value), id="value", read_only=not self.editable,
                           soft_wrap=True, show_line_numbers=False)
            hint = "El valor actual es NULL. " if self.value is None else ""
            hint += "Ctrl+S guarda · Esc cancela" if self.editable else (self.why or "Solo lectura")
            yield Label(hint, id="hint")
            with Horizontal(id="buttons"):
                yield Button("Copiar", id="copy", variant="primary")
                if self.editable:
                    yield Button("Poner NULL", id="null")
                    yield Button("Guardar", id="save", variant="success")
                yield Button("Cancelar", id="cancel")

    def on_mount(self) -> None:
        self.query_one(TextArea).focus()

    def action_save(self) -> None:
        if self.editable:
            self.dismiss({"action": "save", "value": self.query_one(TextArea).text})

    @on(Button.Pressed)
    def pressed(self, event: Button.Pressed) -> None:
        b = event.button.id
        if b == "copy":
            ta = self.query_one(TextArea)
            copy_to_clipboard(self.app, ta.selected_text or ta.text)
            self.app.notify("Copiado al portapapeles")
        elif b == "save":
            self.action_save()
        elif b == "null":
            self.dismiss({"action": "save", "value": None})
        else:
            self.dismiss(None)


class BrowserScreen(Screen):
    DEFAULT_CSS = """
    BrowserScreen { layout: horizontal; }
    #side { width: 26; border-right: tall $panel; }
    #side Input { margin: 0; }
    #tables { height: 1fr; border: none; }
    #main { width: 1fr; }
    #sqlpane { height: auto; display: none; border-bottom: tall $panel; }
    #sqlpane.open { display: block; }
    #sql { height: 8; border: none; }
    #sqlbar { height: 1; padding: 0 1; }
    #sqlbar Button { height: 1; border: none; min-width: 5; margin-right: 1; }
    #run { background: $success-darken-1; color: $text; text-style: bold; }
    #sqlmsg { width: 1fr; color: $text-muted; }
    #filterbar { height: 3; display: none; padding: 0 1; }
    #filterbar.open { display: block; }
    #filterbar Label { padding: 1 1 0 0; }
    #filter { width: 1fr; }
    #filterbar Button { min-width: 5; margin-left: 1; }
    #chips { height: auto; padding: 0 1; color: $warning; }
    #grid { height: 1fr; }
    #pager { height: 1; padding: 0 1; scrollbar-size: 0 0; }
    #pager Button { height: 1; min-width: 5; border: none; margin: 0 1 0 0; }
    #pager Button.size { min-width: 4; background: $panel; }
    #pager Button.size.active { background: $accent; color: $text; text-style: bold; }
    #pageinfo { width: auto; min-width: 22; content-align: center middle; }
    #sizelabel { margin-left: 2; color: $text-muted; }
    #status { height: 1; padding: 0 1; background: $panel; color: $text-muted; }
    """
    BINDINGS = [
        Binding("q", "app.quit", "Salir"),
        Binding("b", "back", "← Bases de datos"),
        Binding("f", "filter_column", "Filtrar columna"),
        Binding("x", "clear_filters", "Quitar filtros"),
        Binding("c", "copy_cell", "Copiar celda"),
        Binding("e", "edit_cell", "Editar"),
        Binding("n", "page(1)", "Pág. sig."),
        Binding("p", "page(-1)", "Pág. ant."),
        Binding("r", "reload", "Recargar"),
        Binding("1", "size(10)", "10/pág", show=False),
        Binding("2", "size(25)", "25/pág", show=False),
        Binding("3", "size(50)", "50/pág", show=False),
        Binding("s", "sql", "Editor SQL"),
        Binding("f5", "run_sql", "Ejecutar SQL", priority=True),
        Binding("ctrl+enter", "run_sql", "Ejecutar SQL", show=False, priority=True),
        Binding("ctrl+r", "run_sql", "Ejecutar SQL", show=False, priority=True),
        Binding("escape", "close_filter", show=False),
    ]

    def __init__(self, root, conn_info, label=""):
        super().__init__()
        self.root, self.conn_info = root, conn_info
        self.label = label or config.conn_label(conn_info)
        self.db = None
        self.tables: list[Table] = []
        self.table: Table | None = None
        self.cols: list[str] = []
        self.vis: list[int] = []
        self.rows: list[list] = []
        self.total = 0
        self.row_offset = 0
        self.filters: dict[str, str] = {}
        self.numeric: set[str] = set()
        self.filter_col: str | None = None
        self._debounce = None
        self.page_size = 25
        self._count_key = None
        self.lock = threading.Lock()

    # ------------------------------------------------------------------ UI
    def compose(self) -> ComposeResult:
        with Vertical(id="side"):
            yield Input(placeholder="Buscar tabla…", id="tsearch")
            yield OptionList(id="tables")
        with Vertical(id="main"):
            with Vertical(id="sqlpane"):
                ta = TextArea(id="sql", show_line_numbers=True, tab_behavior="indent")
                if "sql" in ta.available_languages:
                    ta.language = "sql"
                yield ta
                with Horizontal(id="sqlbar"):
                    yield Button("▶ Ejecutar (F5)", id="run")
                    yield Label("Escribe SQL · F5 o Ctrl+R ejecuta (o solo lo seleccionado) · Esc vuelve a la tabla", id="sqlmsg")
                    yield Button("✕", id="sqlclose", tooltip="Cerrar editor (s)")
            with Horizontal(id="filterbar"):
                yield Label("🔍", id="flabel")
                yield Input(placeholder="texto, =5, >100, null…", id="filter")
                yield Button("✕", id="fclear", tooltip="Quitar este filtro")
            yield Static("", id="chips")
            yield DataTable(id="grid", cursor_type="cell", zebra_stripes=True)
            with HorizontalScroll(id="pager"):
                yield Button("◀", id="prev", tooltip="Página anterior (p)")
                yield Label("", id="pageinfo")
                yield Button("▶", id="next", tooltip="Página siguiente (n)")
                yield Label("Filas por página:", id="sizelabel")
                for n in PAGE_SIZES:
                    yield Button(str(n), id=f"size{n}", classes="size")
            yield Static("", id="status")
        yield ShortcutBar()

    def on_mount(self) -> None:
        self.app.sub_title = f"{self.label} · {self.conn_info['kind']}"
        self.query_one(f"#size{self.page_size}").add_class("active")
        self.status("Conectando…")
        self.open_db()

    def status(self, msg: str) -> None:
        self.query_one("#status", Static).update(msg)

    @work(thread=True, group="connect")
    def open_db(self) -> None:
        try:
            self.db = connect(self.conn_info)
            tables = self.db.tables()
        except Exception as e:  # noqa: BLE001
            self.app.call_from_thread(self.status, f"[b red]No se pudo conectar:[/] {e}")
            return
        self.app.call_from_thread(self.show_tables, tables)

    def show_tables(self, tables: list[Table]) -> None:
        self.tables = tables
        self.fill_table_list("")
        n_t = sum(not t.is_view for t in tables)
        self.status(f"{n_t} tablas, {len(tables) - n_t} vistas · haz clic en una tabla")
        ol = self.query_one("#tables", OptionList)
        ol.focus()
        if tables:
            ol.highlighted = 0
            self.load_table(tables[0])

    def fill_table_list(self, text: str) -> None:
        ol = self.query_one("#tables", OptionList)
        ol.clear_options()
        text = text.lower()
        for i, t in enumerate(self.tables):
            if text in t.name.lower():
                icon = "◫" if t.is_view else "▦"
                ol.add_option(Option(Text.assemble((icon + " ", "dim"), t.name), id=str(i)))

    @on(Input.Changed, "#tsearch")
    def search_tables(self, event: Input.Changed) -> None:
        self.fill_table_list(event.value)

    @on(OptionList.OptionSelected, "#tables")
    def table_clicked(self, event: OptionList.OptionSelected) -> None:
        self.load_table(self.tables[int(event.option.id)])

    # -------------------------------------------------------------- datos
    def load_table(self, t: Table) -> None:
        if self.table is not t:
            self.table, self.filters, self.row_offset, self.numeric = t, {}, 0, set()
            self.close_filter_bar()
            self.query_one("#grid", DataTable).clear(columns=True)
            self.cols = []
        self.fetch()

    @work(thread=True, exclusive=True, group="db")
    def fetch(self) -> None:
        t = self.table
        if not t or not self.db:
            return
        filters = dict(self.filters)
        if getattr(t, "memory", None) is not None:
            cols, all_rows = t.memory
            rows = [r for r in all_rows if mem_match(cols, r, filters, self.numeric)]
            page = rows[self.row_offset:self.row_offset + self.page_size]
            self.app.call_from_thread(self.show_rows, t, cols, page, len(rows))
            return
        ckey = (t.name, t.query, tuple(sorted(filters.items())))
        try:
            with self.lock:
                cols, rows, total = self.db.fetch(t, filters, set(self.numeric), self.page_size,
                                                  self.row_offset, count=ckey != self._count_key)
            if total is not None:
                self._count_key = ckey
        except Exception as e:  # noqa: BLE001
            self.app.call_from_thread(self.status, f"[b red]Error:[/] {e}")
            return
        self.app.call_from_thread(self.show_rows, t, cols, rows, total)

    def show_rows(self, t: Table, cols, rows, total) -> None:
        if t is not self.table:
            return
        grid = self.query_one("#grid", DataTable)
        cursor = grid.cursor_coordinate
        for i, c in enumerate(cols):
            if any(isinstance(r[i], NUMERIC) and not isinstance(r[i], bool) for r in rows):
                self.numeric.add(c)
        if cols != self.cols:
            self.cols = cols
            self.vis = [i for i, c in enumerate(cols) if c != "__rowid__"]
            grid.clear(columns=True)
            for i in self.vis:
                grid.add_column(self.header(cols[i]), key=cols[i])
        else:
            grid.clear()
            self.refresh_headers()
        self.rows = rows
        if total is not None:
            self.total = total
        for n, r in enumerate(rows):
            grid.add_row(*(cell(r[i]) for i in self.vis), key=str(n))
        if rows:
            grid.move_cursor(row=min(cursor.row, len(rows) - 1), column=cursor.column)
        self.update_status()
        self.update_chips()

    def header(self, col: str) -> Text:
        src = self.table and (self.table.base or self.table)
        key = "🔑 " if src and col in (src.pk or []) else ""
        if col in self.filters:
            return Text.assemble(key, (col, "bold"), (f" 🔍{self.filters[col]}", "bold yellow"))
        return Text.assemble(key, (col, "bold"), (" 🔍", "dim"))

    def refresh_headers(self) -> None:
        grid = self.query_one("#grid", DataTable)
        for col_key, column in grid.columns.items():
            column.label = self.header(col_key.value)
        grid.refresh()

    def update_status(self) -> None:
        t = self.table
        pages = max(1, -(-self.total // self.page_size))
        page = self.row_offset // self.page_size + 1
        self.query_one("#pageinfo", Label).update(f"Pág. {page} de {pages}")
        self.query_one("#prev", Button).disabled = page <= 1
        self.query_one("#next", Button).disabled = page >= pages
        if not self.rows:
            rng = "sin filas"
        else:
            rng = f"filas {self.row_offset + 1}–{self.row_offset + len(self.rows)} de {self.total}"
        if t.query is not None:
            kind = "consulta" + ("" if t.base else " (solo lectura)")
        else:
            kind = "vista (solo lectura)" if t.is_view else "tabla"
        tip = " · clic en 🔍 para filtrar · doble clic en una celda para editar/copiar"
        name = f" [b]{t.base.name}[/]" if t.query is not None and t.base else ("" if t.query is not None else f" [b]{t.name}[/]")
        self.status(f"{kind}{name} · {rng}{tip}")

    def update_chips(self) -> None:
        chips = "  ".join(f"🔍 {c}: {v}" for c, v in self.filters.items() if v)
        self.query_one("#chips", Static).update(chips + ("   (x = quitar filtros)" if chips else ""))

    # ------------------------------------------------------------- filtros
    @on(DataTable.HeaderSelected, "#grid")
    def header_clicked(self, event: DataTable.HeaderSelected) -> None:
        self.open_filter(event.column_key.value)

    def open_filter(self, col: str) -> None:
        self.filter_col = col
        bar = self.query_one("#filterbar")
        bar.add_class("open")
        self.query_one("#flabel", Label).update(Text.assemble("🔍 ", (col, "bold")))
        inp = self.query_one("#filter", Input)
        inp.value = self.filters.get(col, "")
        inp.placeholder = ("número, =5, >100, null…" if col in self.numeric else "contiene…, =exacto, null…")
        inp.focus()

    def close_filter_bar(self) -> None:
        self.query_one("#filterbar").remove_class("open")
        self.filter_col = None

    def action_close_filter(self) -> None:
        if self.filter_col:
            self.close_filter_bar()
            self.query_one("#grid").focus()
        elif self.query_one("#sql", TextArea).has_focus:
            self.query_one("#grid").focus()

    def action_filter_column(self) -> None:
        grid = self.query_one("#grid", DataTable)
        if self.cols:
            self.open_filter(self.cols[self.vis[grid.cursor_coordinate.column]])

    @on(Input.Changed, "#filter")
    def filter_typed(self, event: Input.Changed) -> None:
        if self._debounce:
            self._debounce.stop()
        self._debounce = self.set_timer(0.35, self.apply_filter)

    @on(Input.Submitted, "#filter")
    def filter_submitted(self) -> None:
        self.apply_filter()
        self.close_filter_bar()
        self.query_one("#grid").focus()

    def apply_filter(self) -> None:
        if not self.filter_col:
            return
        val = self.query_one("#filter", Input).value
        if val.strip():
            self.filters[self.filter_col] = val
        else:
            self.filters.pop(self.filter_col, None)
        self.row_offset = 0
        self.fetch()

    @on(Button.Pressed, "#fclear")
    def filter_clear(self) -> None:
        self.query_one("#filter", Input).value = ""
        self.apply_filter()
        self.close_filter_bar()

    def action_clear_filters(self) -> None:
        self.filters.clear()
        self.close_filter_bar()
        self.row_offset = 0
        self.fetch()

    # ------------------------------------------------------------- celdas
    def current(self):
        grid = self.query_one("#grid", DataTable)
        if not self.rows:
            return None
        r, c = grid.cursor_coordinate
        if r >= len(self.rows):
            return None
        return r, self.vis[c]

    @on(DataTable.CellSelected, "#grid")
    def cell_selected(self) -> None:  # doble clic o Enter
        self.action_edit_cell()

    def action_copy_cell(self) -> None:
        cur = self.current()
        if cur:
            r, i = cur
            copy_to_clipboard(self.app, to_text(self.rows[r][i]))
            self.notify(f"Copiado: {self.cols[i]}")

    def action_edit_cell(self) -> None:
        cur = self.current()
        if not cur:
            return
        r, i = cur
        t, col, row = self.table, self.cols[i], self.rows[r]
        key = self.row_key(row)
        why = ""
        if t.query is not None and t.base is None:
            why = "Resultado de consulta: solo lectura (para editar, consulta una sola tabla con su clave primaria)."
        elif t.query is not None and key is None:
            why = f"Incluye la clave primaria de {t.base.name} en el SELECT para poder editar."
        elif t.is_view and t.base is None:
            why = "Es una vista: solo lectura."
        elif key is None:
            why = "La tabla no tiene clave primaria: solo lectura."
        target = t.base or t
        title = f"{target.name}.{col}" + (f"  ({', '.join(f'{k}={v}' for k, v in key.items())})" if key else "")
        editable = not why

        def done(result):
            if result and result["action"] == "save":
                self.save_cell(target, col, row[i], result["value"], key)

        self.app.push_screen(CellScreen(title, row[i], editable, why), done)

    def row_key(self, row):
        t = self.table.base or self.table
        if t.is_view or t.pk is None:
            return None
        if t.use_rowid and "__rowid__" in self.cols:
            return {"__rowid__": row[self.cols.index("__rowid__")]}
        if t.pk and all(k in self.cols for k in t.pk):
            return {k: row[self.cols.index(k)] for k in t.pk}
        return None

    @work(thread=True, group="save")
    def save_cell(self, t: Table, col, old, new, key) -> None:
        if new is not None and isinstance(old, NUMERIC) and not isinstance(old, bool):
            try:
                new = int(new) if isinstance(old, int) and new.strip().lstrip("-").isdigit() else type(old)(new)
            except (ValueError, decimal.InvalidOperation):
                pass
        try:
            with self.lock:
                n = self.db.update(t, col, new, key)
        except Exception as e:  # noqa: BLE001
            try:
                self.db.conn.rollback()
            except Exception:
                pass
            self.app.call_from_thread(self.notify, str(e), title="No se guardó", severity="error", timeout=8)
            return
        self.app.call_from_thread(self.notify, f"{col} actualizado ({n} fila)")
        self.app.call_from_thread(self.fetch)

    # -------------------------------------------------------------- varios
    def action_page(self, d: int) -> None:
        new = self.row_offset + d * self.page_size
        if 0 <= new < max(self.total, 1):
            self.row_offset = new
            self.fetch()

    def action_size(self, n: int) -> None:
        self.set_page_size(n)

    def set_page_size(self, n: int) -> None:
        self.query_one(f"#size{self.page_size}").remove_class("active")
        self.page_size = n
        self.query_one(f"#size{n}").add_class("active")
        self.row_offset = 0
        self.fetch()

    @on(Button.Pressed, "#pager Button")
    def pager_pressed(self, event: Button.Pressed) -> None:
        b = event.button.id
        if b == "prev":
            self.action_page(-1)
        elif b == "next":
            self.action_page(1)
        elif b.startswith("size"):
            self.set_page_size(int(b[4:]))
        self.query_one("#grid").focus()

    def action_reload(self) -> None:
        self._count_key = None
        self.fetch()

    # ---------------------------------------------------------- editor SQL
    def action_sql(self) -> None:
        pane = self.query_one("#sqlpane")
        ta = self.query_one("#sql", TextArea)
        if pane.has_class("open") and ta.has_focus:
            pane.remove_class("open")
            self.query_one("#grid").focus()
            return
        pane.add_class("open")
        if not ta.text.strip() and self.table:
            name = (self.table.base or self.table).name
            ta.text = f"SELECT * FROM {name}"
            ta.move_cursor(ta.document.end)
        ta.focus()

    @on(Button.Pressed, "#run")
    def run_pressed(self) -> None:
        self.action_run_sql()

    @on(Button.Pressed, "#sqlclose")
    def sql_close(self) -> None:
        self.query_one("#sqlpane").remove_class("open")
        self.query_one("#grid").focus()

    def action_run_sql(self) -> None:
        pane = self.query_one("#sqlpane")
        if not pane.has_class("open"):
            self.action_sql()
            return
        ta = self.query_one("#sql", TextArea)
        sql = (ta.selected_text or ta.text).strip().rstrip(";").strip()
        if sql:
            self.query_one("#sqlmsg", Label).update("Ejecutando…")
            self.exec_sql(sql)

    @work(thread=True, exclusive=True, group="db")
    def exec_sql(self, sql: str) -> None:
        if not self.db:
            return
        first = first_word(sql)
        t0 = time.perf_counter()
        try:
            if first in ("select", "with", "values", "table"):
                t = Table("consulta", f"({sql}) AS zq", is_view=True, pk=[], query=sql)
                t.base = self.guess_base(sql)
                with self.lock:  # valida la consulta (y su total) antes de mostrarla
                    cols, rows, total = self.db.fetch(t, {}, set(), self.page_size, 0)
                ms = (time.perf_counter() - t0) * 1000
                self.app.call_from_thread(self.show_query, t, cols, rows, total,
                                          f"{total} filas · {ms:.0f} ms")
                return
            with self.lock:
                cols, res = self.db.run(sql)
                tables = self.db.tables()
        except Exception as e:  # noqa: BLE001
            msg = " ".join(str(e).split())
            self.app.call_from_thread(self.query_one("#sqlmsg", Label).update,
                                      Text(f"Error: {msg[:300]}", style="bold red"))
            return
        ms = (time.perf_counter() - t0) * 1000
        if cols is not None:  # PRAGMA, SHOW, EXPLAIN, … ... RETURNING
            t = Table("resultado", "", is_view=True, pk=[], query=sql)
            t.memory = (cols, res)
            self.app.call_from_thread(self.show_query, t, cols, None, len(res),
                                      f"{len(res)} filas · {ms:.0f} ms")
        else:
            self.app.call_from_thread(self.after_statement, tables,
                                      f"Hecho: {res if res >= 0 else 0} filas afectadas · {ms:.0f} ms")

    def guess_base(self, sql: str):
        m = SIMPLE_SELECT.match(sql)
        if not m or re.search(r"\bjoin\b|\bunion\b|\bgroup\s+by\b|\bdistinct\b", sql, re.I):
            return None
        name = m.group(1).replace('"', "").replace("`", "").lower()
        for t in self.tables:
            if not t.is_view and name in (t.name.lower(), t.name.lower().split(".")[-1]):
                return t
        return None

    def show_query(self, t: Table, cols, rows, total, msg) -> None:
        self.table, self.filters, self.row_offset, self.numeric = t, {}, 0, set()
        self._count_key = ("consulta", t.query, ())
        self.close_filter_bar()
        self.cols = []
        self.query_one("#grid", DataTable).clear(columns=True)
        self.query_one("#tables", OptionList).highlighted = None
        self.query_one("#sqlmsg", Label).update(Text("✓ " + msg, style="green"))
        if rows is None:
            self.fetch()
        else:
            self.show_rows(t, cols, rows, total)

    def after_statement(self, tables, msg) -> None:
        self.query_one("#sqlmsg", Label).update(Text("✓ " + msg, style="green"))
        self.tables = tables
        self.fill_table_list(self.query_one("#tsearch", Input).value)
        self._count_key = None
        if self.table and self.table.query is None:
            self.table = next((x for x in tables if x.name == self.table.name), None) or self.table
        self.fetch()

    def action_back(self) -> None:
        self.app.pop_screen()

    def on_unmount(self) -> None:
        if self.db:
            self.db.close()


class PickerScreen(Screen):
    """Pantalla inicial: bases de datos disponibles para conectarse."""

    BINDINGS = [
        Binding("q", "app.quit", "Salir"),
        Binding("r", "rescan", "Buscar de nuevo"),
    ]
    DEFAULT_CSS = """
    PickerScreen { align: center top; }
    #pick { width: 100%; max-width: 110; height: 1fr; padding: 1 2 0 2; }
    #pick-title { text-style: bold; padding-bottom: 1; }
    #pick-root { color: $text-muted; padding-bottom: 1; }
    #dbs { height: 1fr; border: round $panel; }
    #dbs:focus { border: round $accent; }
    #pick-hint { color: $text-muted; padding: 1 0 0 0; }
    """

    def __init__(self, start):
        super().__init__()
        self.start = start
        self.entries: list[tuple[str, dict]] = []

    def compose(self) -> ComposeResult:
        with Vertical(id="pick"):
            yield Label("Elige una base de datos", id="pick-title")
            yield Label("", id="pick-root")
            yield OptionList(id="dbs")
            yield Label("Enter o clic para conectar · r buscar de nuevo · q salir", id="pick-hint")
        yield ShortcutBar()

    def on_mount(self) -> None:
        self.app.sub_title = "bases de datos"
        self.action_rescan()

    def on_screen_resume(self) -> None:
        self.app.sub_title = "bases de datos"
        self.query_one("#dbs").focus()

    def action_rescan(self) -> None:
        self.root, items = config.candidates(self.start)
        self.query_one("#pick-root", Label).update(f"Proyecto: {self.root}")
        self.items = items
        self.server_dbs: dict[int, list[str] | str] = {}
        self.render_list()
        for i, (_, _, c) in enumerate(items):
            if c["kind"] != "sqlite":
                self.load_server(i, c)

    @work(thread=True)
    def load_server(self, i: int, c: dict) -> None:
        try:
            names = list_databases(c)
        except Exception as e:  # noqa: BLE001
            msg = " ".join(str(e).split())
            if "FATAL:" in msg:
                msg = msg.split("FATAL:", 1)[1].strip()
            names = f"no se pudo conectar: {msg[:100]}"
        self.app.call_from_thread(self.set_server, i, names)

    def set_server(self, i, names) -> None:
        self.server_dbs[i] = names
        self.render_list()

    def render_list(self) -> None:
        ol = self.query_one("#dbs", OptionList)
        prev = ol.highlighted
        ol.clear_options()
        self.entries = []
        if not self.items:
            ol.add_option(Option(Text("No encontré bases de datos: falta un .env con DATABASE_URL "
                                      "o archivos .db/.sqlite en el proyecto.", style="yellow"),
                                 disabled=True))
            return
        icons = {"sqlite": "🗎", "postgres": "🐘", "mysql": "🐬"}
        for i, (label, source, c) in enumerate(self.items):
            self.entries.append((label, c))
            ol.add_option(Option(Text.assemble(
                (icons.get(c["kind"], "•") + " ", ""), (label, "bold"),
                (f"   {c['kind']} · {source}", "dim")), id=str(len(self.entries) - 1)))
            extra = self.server_dbs.get(i)
            if c["kind"] == "sqlite":
                continue
            if extra is None:
                ol.add_option(Option(Text("    buscando otras bases en el servidor…", style="dim italic"),
                                     disabled=True))
            elif isinstance(extra, str):
                ol.add_option(Option(Text(f"    {extra}", style="dim red"), disabled=True))
            else:
                for name in extra:
                    if name == c.get("database"):
                        continue
                    c2 = dict(c, database=name)
                    self.entries.append((config.conn_label(c2), c2))
                    ol.add_option(Option(Text.assemble(("    └ ", "dim"), name), id=str(len(self.entries) - 1)))
        ol.highlighted = prev if prev is not None and prev < ol.option_count else 0
        ol.focus()

    @on(OptionList.OptionSelected, "#dbs")
    def chosen(self, event: OptionList.OptionSelected) -> None:
        if event.option.id is None:
            return
        label, c = self.entries[int(event.option.id)]
        if c["kind"] == "sqlite" and not Path(c["path"]).exists():
            self.notify(f"No existe {c['path']}", severity="error")
            return
        self.app.push_screen(BrowserScreen(self.root, c, label))


class ZedDB(App):
    TITLE = "zed-db"
    BINDINGS = [
        Binding("alt+left", "footer(-1)", "◀ atajos", show=False, priority=True),
        Binding("alt+right", "footer(1)", "atajos ▶", show=False, priority=True),
    ]

    def action_footer(self, d: int) -> None:
        try:
            self.screen.query_one(ShortcutBar).scroll_footer(d)
        except Exception:
            pass

    def __init__(self, start=None, conn=None):
        super().__init__()
        self.start, self.conn = start, conn

    def on_mount(self) -> None:
        self.push_screen(PickerScreen(self.start))
        if self.conn:  # abrir directamente una conexión (zed-db --direct)
            root = config.find_root(self.start or os.getcwd()) or Path.cwd()
            self.push_screen(BrowserScreen(root, self.conn))
