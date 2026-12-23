import os
import stat
import tomllib
from dataclasses import dataclass, fields
from pathlib import Path

from .errors import PKVError

CODE_ROOT = Path(__file__).resolve().parents[2]


@dataclass(frozen=True)
class Limits:
    max_archive_bytes: int = 50 * 1024**3
    max_expanded_bytes: int = 100 * 1024**3
    max_members: int = 250_000
    max_ratio: int = 200
    max_depth: int = 32
    max_record_bytes: int = 16 * 1024**2
    max_records: int = 250_000


@dataclass(frozen=True)
class Config:
    root: Path
    limits: Limits
    allow_source: bool = False


def ensure_plain_path(path: Path) -> None:
    """Reject aliasing through existing links and Windows reparse points."""
    if os.name == "nt":
        from ctypes import windll

        if len(path.drive) != 2 or path.drive[1] != ":" or not path.is_absolute():
            raise PKVError("FORBIDDEN", "Use a local drive path for data and configuration files.")
        if windll.kernel32.GetDriveTypeW(str(path.anchor)) == 4:
            raise PKVError("FORBIDDEN", "Mapped network drives are outside the offline profile.")
        is_reserved = getattr(os.path, "isreserved", None)
        if any(
            ":" in part or (is_reserved(part) if is_reserved else Path(part).is_reserved())
            for part in path.parts[1:]
        ):
            raise PKVError("FORBIDDEN", "Reserved Windows paths are outside the data policy.")
    for component in (*reversed(path.parents), path):
        try:
            info = component.lstat()
        except FileNotFoundError:
            continue
        if stat.S_ISLNK(info.st_mode) or (
            getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
        ):
            raise PKVError("FORBIDDEN", "Linked or reparse-point paths are outside the data policy.")


def private_root(value: Path) -> Path:
    root = Path(os.path.abspath(value))
    ensure_plain_path(root)
    if (CODE_ROOT / "pyproject.toml").is_file() and (
        root.is_relative_to(CODE_ROOT) or CODE_ROOT.is_relative_to(root)
    ):
        raise PKVError("FORBIDDEN", "Choose a private data root separate from the source checkout.")
    if root == root.parent or any((parent / ".git").exists() for parent in (root, *root.parents)):
        raise PKVError("FORBIDDEN", "Choose a private data root outside code repositories.")
    if root.exists() and not root.is_dir():
        raise PKVError("INVALID_INPUT", "The data root must be a directory.")
    return root


def load_config(config_file: Path | None, root_override: Path | None) -> Config:
    base = CODE_ROOT
    values = {}
    if config_file is not None:
        config_file = Path(os.path.abspath(config_file))
        ensure_plain_path(config_file)
        base = config_file.parent
        try:
            with config_file.open("rb") as handle:
                values = tomllib.load(handle)
        except (OSError, ValueError) as exc:
            raise PKVError("INVALID_INPUT", "Cannot read configuration as TOML.") from exc
        if type(values.get("schema_version")) is not int or values["schema_version"] != 1:
            raise PKVError("INVALID_INPUT", "Expected configuration schema version 1.")
    privacy = values.get("privacy", {})
    source = values.get("source", {})
    limits = values.get("import", {})
    if not all(isinstance(section, dict) for section in (privacy, source, limits)):
        raise PKVError("INVALID_INPUT", "Configuration sections must be TOML tables.")
    if values.get("offline", True) is not True or any(
        privacy.get(key, False) is not False for key in ("allow_external", "allow_sync")
    ):
        raise PKVError("FORBIDDEN", "This release supports the offline profile only.")
    if values.get("default_sensitivity", "private") != "private":
        raise PKVError("INVALID_INPUT", "This release uses private source data.")
    if not set(limits) <= {field.name for field in fields(Limits)} or any(
        type(value) is not int or value < 1 for value in limits.values()
    ):
        raise PKVError("INVALID_INPUT", "Import limits must be recognized positive integers.")
    path = values.get("data_root", "../private-data")
    if not isinstance(path, str) or not path:
        raise PKVError("INVALID_INPUT", "The configured data root must be a path.")
    allow_source = source.get("allow_read", False)
    if type(allow_source) is not bool:
        raise PKVError("INVALID_INPUT", "source.allow_read must be a boolean.")
    return Config(private_root(root_override or base / path), Limits(**limits), allow_source)
