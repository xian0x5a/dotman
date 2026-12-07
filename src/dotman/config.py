from __future__ import annotations

import os
from pathlib import Path

from dotman.errors import UsageError
from dotman.models import GitConfig, ManagerConfig, RepoConfig, SnapshotConfig, UiConfig, UiMenusConfig
from dotman.printable import SELECTOR_ID_RESERVED_CHARACTERS, validate_printable
from dotman.sync_commit import validate_commit_message_template
from dotman.toml_utils import load_toml_file


class ManagerConfigLoadError(UsageError):
    def __init__(self, *, path: Path, detail: str, hint: str | None = None) -> None:
        self.path = path
        self.detail = detail
        self.hint = hint
        super().__init__(detail)

    def __str__(self) -> str:
        return self.detail


def _xdg_home(variable: str, default: Path) -> Path:
    # The XDG Base Directory spec: an empty or relative value is invalid and means
    # the default. Taken as is, "" would put dotman's folders under the current directory.
    value = os.environ.get(variable, "")
    return Path(value) if os.path.isabs(value) else default


def default_repo_state_dir(state_key: str) -> Path:
    return default_state_root() / "repos" / state_key


def default_config_root() -> Path:
    config_home = _xdg_home("XDG_CONFIG_HOME", Path.home() / ".config")
    return config_home / "dotman"


def default_config_path() -> Path:
    return default_config_root() / "config.toml"


def default_state_root() -> Path:
    state_home = _xdg_home("XDG_STATE_HOME", Path.home() / ".local" / "state")
    return state_home / "dotman"


def default_snapshot_root() -> Path:
    data_home = _xdg_home("XDG_DATA_HOME", Path.home() / ".local" / "share")
    return data_home / "dotman" / "snapshots"


def expand_declared_path(value: str, *, base_dir: Path | None = None) -> Path:
    """`~` and `$VAR` expanded and a relative path joined to base_dir; no `..` or link resolved."""
    expanded = Path(os.path.expandvars(os.path.expanduser(value)))
    if not expanded.is_absolute() and base_dir is not None:
        expanded = base_dir / expanded
    return expanded


def expand_path(value: str, *, base_dir: Path | None = None, dereference: bool = True) -> Path:
    expanded = expand_declared_path(value, base_dir=base_dir)
    if dereference:
        return expanded.resolve()
    # Managed target paths should keep the user-declared pathname as identity
    # instead of silently following a live symlink to a different file.
    return Path(os.path.abspath(expanded))


def default_local_override_path(repo_name: str) -> Path:
    return default_config_root() / "repos" / repo_name / "local.toml"


def validate_repo_name(repo_name: str) -> None:
    """A repo name is the `repo` in `repo:package` and a directory under `repos/`.

    It follows the package ID rules without namespaces: no selector delimiters,
    no `/` and no `.` (which also rules out `.` and `..` as directories).
    """
    validate_printable(repo_name, kind="repo name")
    if (
        not repo_name.strip()
        or "/" in repo_name
        or any(character in repo_name for character in SELECTOR_ID_RESERVED_CHARACTERS)
    ):
        raise UsageError(
            f"invalid repo name '{repo_name}': a repo name cannot be blank or contain "
            f"{' '.join(SELECTOR_ID_RESERVED_CHARACTERS)} /"
        )


def validate_state_key(state_key: object, *, repo_name: str) -> str:
    if not isinstance(state_key, str):
        raise UsageError(f"repo '{repo_name}' state_key must be a string")
    normalized = state_key.strip()
    if not normalized:
        raise UsageError(f"repo '{repo_name}' state_key must not be empty")
    if normalized in {".", ".."}:
        raise UsageError(f"repo '{repo_name}' state_key must not be '.' or '..'")
    if "/" in normalized or "\\" in normalized:
        raise UsageError(f"repo '{repo_name}' state_key must not contain path separators")
    # Checked on the stripped key, which is the one that names the state directory.
    validate_printable(normalized, kind="state_key", context=f"repo '{repo_name}'")
    return normalized


def validate_symlink_mode(mode: object, *, field_name: str, allowed_values: tuple[str, ...]) -> str:
    if not isinstance(mode, str):
        raise UsageError(f"config {field_name} must be a string")
    normalized = mode.strip()
    if normalized not in allowed_values:
        allowed_text = ", ".join(allowed_values)
        raise UsageError(f"config {field_name} must be one of: {allowed_text}")
    return normalized


def validate_positive_integer(value: object, *, field_name: str) -> int:
    if not isinstance(value, int) or isinstance(value, bool) or value < 1:
        raise UsageError(f"config {field_name} must be an integer >= 1")
    return value


def _load_repo_entry(
    repo_name: str,
    repo_payload: object,
    *,
    config_dir: Path,
    seen_orders: dict[int, str],
    seen_state_keys: dict[str, str],
) -> RepoConfig:
    """Validate one `[repos.<name>]` entry; the seen_* maps catch values another repo already uses."""
    # The name goes first, so a bad name gets its own message and not a state_key one: state_key defaults to it.
    validate_repo_name(repo_name)
    if not isinstance(repo_payload, dict):
        raise UsageError(f"repo entry '{repo_name}' must be a table")
    if "state_path" in repo_payload:
        # Orphan-state discovery only works when every repo state dir is derived from one
        # predictable manager root, so custom per-repo state paths are no longer supported.
        raise UsageError(f"repo '{repo_name}' uses unsupported key 'state_path'; use state_key and migrate bindings under the dotman state root")
    repo_path_value = repo_payload.get("path")
    order_value = repo_payload.get("order")
    if not isinstance(repo_path_value, str):
        raise UsageError(f"repo '{repo_name}' must define string path")
    # The path as written: `~`, `$VAR` and the config directory expand from the user's own
    # environment afterwards, and live-path output escapes whatever those add.
    validate_printable(repo_path_value, kind="path", context=f"repo '{repo_name}'")
    if not isinstance(order_value, int) or isinstance(order_value, bool):
        raise UsageError(f"repo '{repo_name}' must define integer order")
    if order_value in seen_orders:
        raise UsageError(
            f"repo order values must be unique: {repo_name} and {seen_orders[order_value]} both use {order_value}"
        )
    seen_orders[order_value] = repo_name
    state_key = validate_state_key(repo_payload.get("state_key", repo_name), repo_name=repo_name)
    if state_key in seen_state_keys:
        raise UsageError(
            f"repo state_key values must be unique: {repo_name} and {seen_state_keys[state_key]} both use '{state_key}'"
        )
    seen_state_keys[state_key] = repo_name
    return RepoConfig(
        name=repo_name,
        path=expand_path(repo_path_value, base_dir=config_dir),
        declared_path=expand_declared_path(repo_path_value, base_dir=config_dir),
        order=order_value,
        state_key=state_key,
        state_path=default_repo_state_dir(state_key).resolve(),
        local_override_path=default_local_override_path(repo_name).resolve(),
    )


def load_manager_config(config_path: str | Path | None = None) -> ManagerConfig:
    resolved_path = Path(config_path) if config_path is not None else default_config_path()
    resolved_path = resolved_path.expanduser().resolve()
    missing_config_hint = "Create config.toml with at least one [repos.<name>] entry, or pass --config <config-path>."
    if not resolved_path.exists():
        raise ManagerConfigLoadError(
            path=resolved_path,
            detail="manager config file does not exist",
            hint=missing_config_hint,
        )
    if not resolved_path.is_file():
        raise ManagerConfigLoadError(
            path=resolved_path,
            detail="manager config path is not a file",
            hint=missing_config_hint,
        )
    payload = load_toml_file(resolved_path, context="manager config")
    repos_payload = payload.get("repos")
    if not isinstance(repos_payload, dict) or not repos_payload:
        raise UsageError("config must define at least one [repos.<name>] entry")

    repos: dict[str, RepoConfig] = {}
    seen_orders: dict[int, str] = {}
    seen_state_keys: dict[str, str] = {}
    for repo_name, repo_payload in repos_payload.items():
        try:
            repos[repo_name] = _load_repo_entry(
                repo_name,
                repo_payload,
                config_dir=resolved_path.parent,
                seen_orders=seen_orders,
                seen_state_keys=seen_state_keys,
            )
        except UsageError as exc:
            # Every `[repos]` entry error has this shape, so the user knows which file to open.
            raise ManagerConfigLoadError(path=resolved_path, detail=str(exc)) from None

    symlinks_payload = payload.get("symlinks", {})
    if not isinstance(symlinks_payload, dict):
        raise UsageError("config [symlinks] must be a table")
    file_symlink_mode = validate_symlink_mode(
        symlinks_payload.get("file_symlink_mode", "prompt"),
        field_name="symlinks.file_symlink_mode",
        allowed_values=("prompt", "follow"),
    )
    dir_symlink_mode = validate_symlink_mode(
        symlinks_payload.get("dir_symlink_mode", "fail"),
        field_name="symlinks.dir_symlink_mode",
        allowed_values=("fail", "follow"),
    )

    snapshots_payload = payload.get("snapshots", {})
    if not isinstance(snapshots_payload, dict):
        raise UsageError("config [snapshots] must be a table")
    enabled_value = snapshots_payload.get("enabled", True)
    if not isinstance(enabled_value, bool):
        raise UsageError("config snapshots.enabled must be a boolean")
    snapshot_path_value = snapshots_payload.get("path")
    if snapshot_path_value is not None and not isinstance(snapshot_path_value, str):
        raise UsageError("config snapshots.path must be a string")
    snapshot_path = (
        expand_path(snapshot_path_value, base_dir=resolved_path.parent)
        if snapshot_path_value is not None
        else default_snapshot_root().resolve()
    )
    max_generations_value = validate_positive_integer(
        snapshots_payload.get("max_generations", 10),
        field_name="snapshots.max_generations",
    )

    if "selection_menu" in payload:
        raise UsageError("config [selection_menu] is no longer supported; use [ui] and [ui.menus]")
    ui_payload = payload.get("ui", {})
    if not isinstance(ui_payload, dict):
        raise UsageError("config [ui] must be a table")
    ui_menus_payload = ui_payload.get("menus", {})
    if not isinstance(ui_menus_payload, dict):
        raise UsageError("config [ui.menus] must be a table")
    full_paths_value = ui_payload.get("full_paths", False)
    if not isinstance(full_paths_value, bool):
        raise UsageError("config ui.full_paths must be a boolean")
    compact_path_tail_segments_value = validate_positive_integer(
        ui_payload.get("compact_path_tail_segments", 2),
        field_name="ui.compact_path_tail_segments",
    )
    bottom_up_value = ui_menus_payload.get("bottom_up", True)
    if not isinstance(bottom_up_value, bool):
        raise UsageError("config ui.menus.bottom_up must be a boolean")

    git_payload = payload.get("git", {})
    if not isinstance(git_payload, dict):
        raise UsageError("config [git] must be a table")
    git = GitConfig(**({"commit_message": validate_commit_message_template(git_payload["commit_message"])}
                       if "commit_message" in git_payload else {}))

    return ManagerConfig(
        config_path=resolved_path,
        repos=repos,
        snapshots=SnapshotConfig(
            enabled=enabled_value,
            path=snapshot_path,
            max_generations=max_generations_value,
        ),
        ui=UiConfig(
            full_paths=full_paths_value,
            compact_path_tail_segments=compact_path_tail_segments_value,
            menus=UiMenusConfig(bottom_up=bottom_up_value),
        ),
        git=git,
        file_symlink_mode=file_symlink_mode,
        dir_symlink_mode=dir_symlink_mode,
    )
