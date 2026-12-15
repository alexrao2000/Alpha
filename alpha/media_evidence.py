"""Bounded local binary evidence for trusted command adapters.

The engine treats media as opaque bytes, not a particular provider's input.
Adapters and independent graders decide how to decode and measure evidence.
"""
from hashlib import sha256
from pathlib import Path
import re
import shutil

MAX_FILE_BYTES = 64 * 1024 * 1024
MAX_TOTAL_BYTES = 128 * 1024 * 1024
MAX_FILES = 32
MIME = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9.+-]*/[a-zA-Z0-9][a-zA-Z0-9.+-]*$")


def relative_path(root, name):
    if not isinstance(name, str) or not name or len(name) > 512:
        raise ValueError("Media paths must be nonempty relative paths.")
    path = Path(name)
    if path.is_absolute() or any(p in ("..", ".") for p in name.replace("\\", "/").split("/")) or "\\" in name:
        raise ValueError("Media paths must remain inside their working directory.")
    target = root / path
    if target == root or not target.resolve().is_relative_to(root.resolve()):
        raise ValueError("Media path escaped its working directory.")
    return target


def copy_inputs(assets, world, resources):
    if not isinstance(assets, dict) or len(assets) > MAX_FILES:
        raise ValueError("Declare up to 32 binary input assets.")
    total = 0
    for name, source_name in assets.items():
        if not isinstance(source_name, str) or source_name not in resources:
            raise ValueError("Binary inputs must reference declared adapter resources.")
        source = resources[source_name]
        target = relative_path(world, name)
        size = source.stat().st_size
        total += size
        if size > MAX_FILE_BYTES or total > MAX_TOTAL_BYTES or target.exists():
            raise ValueError("Input asset exceeds limits or collides with another file.")
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, target)


def collect_outputs(declarations, world, destination):
    """Copy only declared output files; return a metadata-only inventory."""
    if not isinstance(declarations, list) or len(declarations) > MAX_FILES:
        raise ValueError("Declare up to 32 media artifacts.")
    inventory, seen, total = [], set(), 0
    for item in declarations:
        if not isinstance(item, dict) or set(item) != {"path", "mime_type"}:
            raise ValueError("Each output artifact needs a path and MIME type.")
        name, mime = item["path"], item["mime_type"]
        if not isinstance(mime, str) or len(mime) > 160 or not MIME.fullmatch(mime):
            raise ValueError("Invalid artifact MIME type.")
        source = relative_path(world, name)
        # Do not follow symbolic links, including links in parent directories.
        if any(p.is_symlink() for p in [source, *source.parents] if p != world and p.is_relative_to(world)):
            raise ValueError("Artifact symlinks are not allowed.")
        if not source.is_file() or source.resolve() in seen:
            raise ValueError("Output artifact must be a unique regular file.")
        seen.add(source.resolve())
        size = source.stat().st_size
        total += size
        if size > MAX_FILE_BYTES or total > MAX_TOTAL_BYTES:
            raise ValueError("Output media exceeds byte limits.")
        target = relative_path(destination, name)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, target)
        digest = sha256()
        with target.open("rb") as stream:
            for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                digest.update(chunk)
        inventory.append({"path": name, "mime_type": mime, "bytes": size, "sha256": digest.hexdigest()})
    return inventory
