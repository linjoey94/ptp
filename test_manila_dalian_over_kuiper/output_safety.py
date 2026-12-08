"""Refuse to reuse output paths that contain earlier experiment results."""
from pathlib import Path


def require_unused_outputs(paths, *, allow_empty_directories=False):
    conflicts = []
    for value in paths:
        path = Path(value)
        if not path.exists() and not path.is_symlink():
            continue
        if (allow_empty_directories and not path.is_symlink()
                and path.is_dir() and not any(path.iterdir())):
            continue
        conflicts.append(str(path))
    if conflicts:
        raise FileExistsError(
            "Refusing to overwrite existing experiment outputs:\n"
            + "\n".join(conflicts)
            + "\nUse rerun_with_logging.py to create a new numbered run."
        )
