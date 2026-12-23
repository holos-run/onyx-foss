#!/usr/bin/env python3
"""Prints the version of the database schema that this checkout makes:

    <revision of the newest migration>.<16 hex digits of a digest>

The digest is of every migration, since one that somebody edits keeps its
revision. The image workflows put it in the label run.holos.capabilities.schema
of onyx-app, which .holos/preview.yaml names in shared.version. Previews whose
images have the same version share one set of data.

It runs no code of a migration, only reads it, and needs only Python's own
library.

    python3 deployment/holos/schema_version.py [directory of the migrations]
"""

import ast
import hashlib
import sys
from pathlib import Path

VERSIONS = Path(__file__).resolve().parents[2] / "backend" / "alembic" / "versions"


def revisions(source: str) -> tuple[str | None, set[str]]:
    """The revision of a migration, and those that it follows."""
    values: dict[str, object] = {}
    for node in ast.parse(source).body:
        if isinstance(node, ast.Assign):
            targets = node.targets
        elif isinstance(node, ast.AnnAssign):
            targets = [node.target]
        else:
            continue
        for target in targets:
            if (
                isinstance(target, ast.Name)
                and target.id in ("revision", "down_revision")
                and node.value is not None
            ):
                values[target.id] = ast.literal_eval(node.value)
    revision = values.get("revision")
    down = values.get("down_revision")
    follows: set[str] = set()
    if isinstance(down, str):
        follows = {down}
    elif isinstance(down, (tuple, list)):
        follows = {str(d) for d in down}
    return (revision if isinstance(revision, str) else None), follows


def schema_version(directory: Path) -> str:
    digest = hashlib.sha256()
    made: set[str] = set()
    followed: set[str] = set()
    for path in sorted(directory.glob("*.py")):
        content = path.read_bytes()
        # The name and the length keep two files apart from one.
        digest.update(f"{path.name}\0{len(content)}\0".encode())
        digest.update(content)
        revision, follows = revisions(content.decode())
        if revision:
            made.add(revision)
        followed |= follows
    newest = sorted(made - followed)
    if len(newest) != 1:
        raise SystemExit(
            f"{directory} has {len(newest)} newest migrations, not one"
            + (f": {', '.join(newest)}. Rebase the later one." if newest else ".")
        )
    return f"{newest[0]}.{digest.hexdigest()[:16]}"


if __name__ == "__main__":
    print(schema_version(Path(sys.argv[1]) if len(sys.argv) > 1 else VERSIONS))
