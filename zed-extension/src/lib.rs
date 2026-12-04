//! envdb for Zed: registers the `envdb` MCP server, which gives the Agent Panel
//! read-only access (writes are opt-in) to the databases configured in the
//! project's `.env` files.
//!
//! The server is a Python package. To avoid asking users to install Python,
//! the extension downloads a standalone `uv` binary from GitHub releases and
//! starts the server with `uv tool run --from envdb python -m zeddb mcp`; uv fetches a
//! suitable Python and the package on first use and caches them.

use std::{collections::HashMap, fs};

use schemars::JsonSchema;
use serde::Deserialize;
use zed_extension_api::{
    self as zed, settings::ContextServerSettings, Command, ContextServerConfiguration,
    ContextServerId, Project, Result,
};

const UV_REPO: &str = "astral-sh/uv";
const DEFAULT_PACKAGE: &str = "envdb";

/// Settings accepted under `context_servers.envdb.settings`.
#[derive(Debug, Default, Deserialize, JsonSchema)]
#[serde(default)]
struct EnvdbSettings {
    /// Allow the agent to modify data (INSERT/UPDATE/DELETE/DDL) through the
    /// `execute_statement` tool. Off by default: everything is read-only.
    allow_writes: bool,
    /// Folder whose .env files are scanned. Defaults to the folder Zed starts
    /// the server in; the agent can also pass `project_path` to each tool.
    project_path: Option<String>,
    /// Maximum rows returned by a single tool call (default 500).
    max_rows: Option<u32>,
    /// Package spec handed to `uv tool run --from`: "envdb", "envdb==0.3.0",
    /// or a local path / git URL for development.
    package: Option<String>,
}

struct EnvdbExtension {
    cached_uv: Option<String>,
}

impl EnvdbExtension {
    fn uv_binary(&mut self) -> Result<String> {
        if let Some(path) = &self.cached_uv {
            if fs::metadata(path).is_ok_and(|m| m.is_file()) {
                return Ok(path.clone());
            }
        }

        let (os, arch) = zed::current_platform();
        let target = format!(
            "{}-{}",
            match arch {
                zed::Architecture::Aarch64 => "aarch64",
                zed::Architecture::X8664 => "x86_64",
                zed::Architecture::X86 => "i686",
            },
            match os {
                zed::Os::Mac => "apple-darwin",
                zed::Os::Linux => "unknown-linux-gnu",
                zed::Os::Windows => "pc-windows-msvc",
            }
        );
        let (ext, file_type, exe) = match os {
            zed::Os::Windows => ("zip", zed::DownloadedFileType::Zip, "uv.exe"),
            _ => ("tar.gz", zed::DownloadedFileType::GzipTar, "uv"),
        };

        let release = match zed::latest_github_release(
            UV_REPO,
            zed::GithubReleaseOptions {
                require_assets: true,
                pre_release: false,
            },
        ) {
            Ok(release) => release,
            // Offline: fall back to any uv downloaded earlier.
            Err(err) => return find_existing_uv(exe).ok_or(err),
        };

        let asset_name = format!("uv-{target}.{ext}");
        let asset = release
            .assets
            .iter()
            .find(|a| a.name == asset_name)
            .ok_or_else(|| format!("no uv build for this platform ({asset_name})"))?;

        let version_dir = format!("uv-{}", release.version);
        // Linux/macOS archives contain a `uv-<target>/` folder; the Windows zip does not.
        let binary_path = match os {
            zed::Os::Windows => format!("{version_dir}/{exe}"),
            _ => format!("{version_dir}/uv-{target}/{exe}"),
        };

        if !fs::metadata(&binary_path).is_ok_and(|m| m.is_file()) {
            zed::download_file(&asset.download_url, &version_dir, file_type)
                .map_err(|e| format!("failed to download uv: {e}"))?;
            zed::make_file_executable(&binary_path)?;
            // Remove older uv downloads.
            if let Ok(entries) = fs::read_dir(".") {
                for entry in entries.flatten() {
                    let name = entry.file_name().to_string_lossy().to_string();
                    if name.starts_with("uv-") && name != version_dir {
                        fs::remove_dir_all(entry.path()).ok();
                    }
                }
            }
        }

        let absolute = absolute(&binary_path);
        self.cached_uv = Some(absolute.clone());
        Ok(absolute)
    }
}

fn absolute(relative: &str) -> String {
    std::env::current_dir()
        .map(|d| d.join(relative).to_string_lossy().to_string())
        .unwrap_or_else(|_| relative.to_string())
}

fn find_existing_uv(exe: &str) -> Option<String> {
    let entries = fs::read_dir(".").ok()?;
    for entry in entries.flatten() {
        let dir = entry.path();
        if !entry.file_name().to_string_lossy().starts_with("uv-") {
            continue;
        }
        let mut candidates = vec![dir.join(exe)];
        if let Ok(inner) = fs::read_dir(&dir) {
            candidates.extend(inner.flatten().map(|e| e.path().join(exe)));
        }
        if let Some(found) = candidates.into_iter().find(|p| p.is_file()) {
            return Some(absolute(&found.to_string_lossy()));
        }
    }
    None
}

impl zed::Extension for EnvdbExtension {
    fn new() -> Self {
        Self { cached_uv: None }
    }

    fn context_server_command(
        &mut self,
        context_server_id: &ContextServerId,
        project: &Project,
    ) -> Result<Command> {
        let server_settings = ContextServerSettings::for_project(context_server_id.as_ref(), project)?;

        let settings: EnvdbSettings = match server_settings.settings {
            Some(value) => serde_json::from_value(value).map_err(|e| format!("invalid envdb settings: {e}"))?,
            None => EnvdbSettings::default(),
        };

        let mut env: HashMap<String, String> = HashMap::new();
        if settings.allow_writes {
            env.insert("ENVDB_ALLOW_WRITES".into(), "1".into());
        }
        if let Some(path) = settings.project_path.filter(|p| !p.is_empty()) {
            env.insert("ENVDB_PROJECT".into(), path);
        }
        if let Some(max_rows) = settings.max_rows {
            env.insert("ENVDB_MAX_ROWS".into(), max_rows.to_string());
        }

        // A user-provided command overrides the managed uv install.
        if let Some(command) = server_settings.command.and_then(|c| c.path.map(|p| (p, c.arguments, c.env))) {
            let (path, args, extra_env) = command;
            env.extend(extra_env.unwrap_or_default());
            return Ok(Command {
                command: path,
                args: args.unwrap_or_else(|| vec!["mcp".into()]),
                env: env.into_iter().collect(),
            });
        }

        let package = settings.package.unwrap_or_else(|| DEFAULT_PACKAGE.to_string());
        let uv = self.uv_binary()?;
        Ok(Command {
            command: uv,
            args: vec![
                "tool".into(),
                "run".into(),
                "--quiet".into(),
                "--from".into(),
                package,
                // `python -m` instead of the `envdb` entry point: the entry
                // point is a shell shim that needs PATH, which Zed may not pass.
                "python".into(),
                "-m".into(),
                "zeddb".into(),
                "mcp".into(),
            ],
            env: env.into_iter().collect(),
        })
    }

    fn context_server_configuration(
        &mut self,
        _context_server_id: &ContextServerId,
        _project: &Project,
    ) -> Result<Option<ContextServerConfiguration>> {
        let installation_instructions = include_str!("../configuration/installation_instructions.md").to_string();
        let default_settings = include_str!("../configuration/default_settings.jsonc").to_string();
        let settings_schema = serde_json::to_string(&schemars::schema_for!(EnvdbSettings))
            .map_err(|e| e.to_string())?;

        Ok(Some(ContextServerConfiguration {
            installation_instructions,
            default_settings,
            settings_schema,
        }))
    }
}

zed::register_extension!(EnvdbExtension);
