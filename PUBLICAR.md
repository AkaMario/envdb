# Cómo publicar envdb

Todo está listo; estos pasos usan tus cuentas y son públicos.

## 1. GitHub (repo `AkaMario/envdb`)

```sh
gh repo create AkaMario/envdb --public --source . --push \
  --description "Let your AI agent see your database: MCP server for the databases in your .env"
```

## 2. PyPI (paquete `envdb`)

1. Crea cuenta en https://pypi.org y un API token (Account settings → API tokens).
2. Publica:

```sh
rm -rf dist && uv build
uv publish            # te pide el token (usuario __token__)
```

Comprueba: `uvx envdb --print` en una carpeta con `.env`.

## 3. Registro oficial de MCP (`io.github.AkaMario/envdb`)

El README ya contiene `<!-- mcp-name: io.github.AkaMario/envdb -->`, que el registro usa para
verificar que el paquete de PyPI es tuyo.

```sh
curl -L "https://github.com/modelcontextprotocol/registry/releases/latest/download/mcp-publisher_linux_amd64.tar.gz" | tar xz mcp-publisher
./mcp-publisher login github
./mcp-publisher validate
./mcp-publisher publish
```

## 4. Extensión de Zed (cuando Zed vuelva a aceptar extensiones MCP)

Zed no acepta extensiones MCP nuevas mientras migra al registro de MCP
(https://github.com/zed-industries/zed/issues/59351). Cuando reabran, o si deciden mantener
las extensiones:

1. Fork de https://github.com/zed-industries/extensions
2. `git submodule add https://github.com/AkaMario/envdb.git extensions/envdb`
3. En `extensions.toml`:

```toml
[envdb]
submodule = "extensions/envdb"
path = "zed-extension"
version = "0.1.0"
```

4. `pnpm sort-extensions`, commit y PR (una extensión por PR).

## Nueva versión

Sube `version` en `pyproject.toml`, `zeddb/__init__.py` y `server.json` (las dos veces),
`uv build && uv publish`, y `mcp-publisher publish`.
