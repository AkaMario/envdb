"""zed-db [carpeta] [--sql | --direct | --print]

  (sin opción)  pantalla para elegir base de datos y visor de tablas
  --direct      abre directamente la conexión del .env
  --sql         abre el editor SQL (harlequin) con la conexión del .env
  --print       muestra lo detectado (sin contraseñas) y sale
  mcp [carpeta] servidor MCP (stdio) para agentes de IA (Zed, Claude Code, Cursor...)
"""
import os
import sys

from . import config


def run():
    if sys.argv[1:2] == ["mcp"]:
        from .mcp_server import main as mcp_main
        if len(sys.argv) > 2 and not sys.argv[2].startswith("-"):
            os.environ["ENVDB_PROJECT"] = sys.argv[2]
        mcp_main()
        return
    args = [a for a in sys.argv[1:] if not a.startswith("-")]
    flags = {a for a in sys.argv[1:] if a.startswith("-")}
    if flags & {"-h", "--help"}:
        print(__doc__)
        return
    start = args[0] if args else (os.environ.get("ZED_WORKTREE_ROOT") or os.getcwd())
    if "--print" in flags:
        root, items = config.candidates(start)
        print(f"zed-db: {root}")
        for label, source, c in items:
            print(f"  {label:30} {source:28} {config.describe(c)}")
        return
    if "--sql" in flags or "--direct" in flags:
        root, key, c = config.resolve(start)
        os.chdir(root)
        if "--sql" in flags:
            cmd, env = config.harlequin_cmd(c)
            os.execve(cmd[0], cmd, env)
        from .app import ZedDB
        ZedDB(start, c).run()
        return
    from .app import ZedDB
    ZedDB(start).run()


def main():
    try:
        run()
    except SystemExit as e:
        if e.code and sys.stdin.isatty() and sys.argv[1:2] != ["mcp"]:
            input("\nPulsa Enter para cerrar...")
        raise


if __name__ == "__main__":
    main()
