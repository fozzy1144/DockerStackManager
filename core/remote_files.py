"""What the file browser knows about remote files, apart from how to fetch them.

Paths on the host are POSIX whatever this program runs on, so they are handled
as strings here rather than with :mod:`pathlib`, which would apply the local
platform's rules. Everything is pure: listing, reading and writing live in
:class:`core.ssh_client.SSHClient`.
"""

from dataclasses import dataclass

MAX_EDIT_BYTES = 2 * 1024 * 1024
"""Largest file the editor opens. Beyond this it is a download, not an edit."""


@dataclass(frozen=True, slots=True)
class RemoteEntry:
    """One item in a remote directory."""

    name: str
    path: str
    is_dir: bool = False
    is_link: bool = False
    size: int = 0
    modified: float = 0.0
    """Seconds since the epoch, as the host reports it."""


def normalize(path: str) -> str:
    """``path`` made absolute-looking and tidy: no ``.``, ``..`` or doubled slashes."""
    parts: list[str] = []
    for part in path.strip().split("/"):
        if part in ("", "."):
            continue
        if part == "..":
            if parts:
                parts.pop()
            continue
        parts.append(part)
    return "/" + "/".join(parts)


def join(directory: str, name: str) -> str:
    return (directory.rstrip("/") or "") + "/" + name


def parent(path: str) -> str:
    """The directory holding ``path``; the root is its own parent."""
    head = path.rstrip("/").rpartition("/")[0]
    return head or "/"


def basename(path: str) -> str:
    return path.rstrip("/").rpartition("/")[2] or "/"


def is_within(path: str, directory: str) -> bool:
    """Whether ``path`` is ``directory`` or somewhere beneath it."""
    directory = directory.rstrip("/")
    return path == (directory or "/") or path.startswith(directory + "/")


def rebase(path: str, old: str, new: str) -> str:
    """``path`` after the directory (or file) ``old`` was renamed to ``new``."""
    return new + path[len(old.rstrip("/")):] if is_within(path, old) else path


def name_error(name: str) -> str:
    """Why ``name`` cannot be a file or folder name, or ``""`` if it can."""
    if not name.strip():
        return "Give it a name."
    if "/" in name or "\0" in name:
        return "A name cannot contain a slash."
    if name in (".", ".."):
        return f"“{name}” is not a name."
    if len(name.encode("utf-8")) > 255:
        return "That name is too long."
    return ""


def sort_entries(entries: list[RemoteEntry]) -> list[RemoteEntry]:
    """Folders first, then files; each alphabetical, ignoring case and a leading dot."""
    return sorted(entries, key=lambda entry: (
        not entry.is_dir, entry.name.lstrip(".").casefold(), entry.name))


def looks_binary(data: bytes) -> bool:
    """Whether ``data`` is something a text editor should not open.

    A NUL byte settles it; otherwise the first stretch has to decode as UTF-8
    (cut mid-character is fine) or be nearly all printable in a legacy encoding.
    """
    sample = data[:8192]
    if b"\0" in sample:
        return True
    try:
        sample.decode("utf-8")
        return False
    except UnicodeDecodeError as error:
        if len(data) > len(sample) and error.start >= len(sample) - 4:
            return False  # Only the cut at the end of the sample is broken.
    odd = sum(byte < 9 or 13 < byte < 32 for byte in sample)
    return odd > len(sample) * 0.05


def human_size(size: int) -> str:
    """``size`` in bytes as a short label: ``812 B``, ``4.2 KB``, ``1.3 GB``."""
    value = float(size)
    for unit in ("B", "KB", "MB", "GB"):
        if value < 1024 or unit == "GB":
            return f"{int(value)} B" if unit == "B" else f"{value:.1f} {unit}"
        value /= 1024
    return f"{value:.1f} GB"


_KINDS_BY_NAME = {
    "dockerfile": "docker", "containerfile": "docker", ".dockerignore": "docker",
    "makefile": "script", ".gitignore": "config", ".env": "env",
}
_KINDS_BY_SUFFIX = {
    "yml": "yaml", "yaml": "yaml",
    "json": "json",
    "env": "env",
    "sh": "script", "bash": "script", "zsh": "script", "py": "script", "service": "config",
    "conf": "config", "cfg": "config", "ini": "config", "toml": "config", "cnf": "config",
    "properties": "config", "timer": "config",
    "md": "text", "txt": "text", "log": "text",
    "png": "image", "jpg": "image", "jpeg": "image", "gif": "image", "svg": "image",
    "webp": "image", "ico": "image",
    "gz": "archive", "tgz": "archive", "zip": "archive", "tar": "archive", "xz": "archive",
    "bz2": "archive", "7z": "archive", "zst": "archive",
    "pem": "key", "key": "key", "crt": "key", "pub": "key",
    "db": "data", "sqlite": "data", "sql": "data",
}


def file_kind(name: str) -> str:
    """A coarse type for ``name``, for its icon and how the editor colours it:
    ``yaml``, ``json``, ``env``, ``script``, ``config``, ``docker``, ``text``,
    ``image``, ``archive``, ``key``, ``data`` or ``file``."""
    lowered = name.casefold()
    if lowered in _KINDS_BY_NAME:
        return _KINDS_BY_NAME[lowered]
    if lowered.startswith(("docker-compose", "compose.")):
        return "yaml"
    if lowered.startswith(".env"):
        return "env"
    if lowered.startswith("dockerfile"):
        return "docker"
    suffix = lowered.rpartition(".")[2] if "." in lowered.lstrip(".") else ""
    return _KINDS_BY_SUFFIX.get(suffix, "file")


HASH_COMMENT_KINDS = frozenset({"yaml", "env", "script", "config", "docker"})
"""Kinds whose files use ``#`` comments — which the editor's highlighter assumes."""
