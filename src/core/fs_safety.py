"""Filesystem safety primitives shared by ``core.install`` and ``core.hook_registration``.

Both modules write into a directory they do not fully control (a user's ``~/.claude``): a
symlink or a Windows junction planted on the way to the target, or as the target itself, must
be refused rather than followed, and a write must never leave a half-written file behind. This
is the one place that logic is written, so both modules import it instead of repeating it.
"""

from __future__ import annotations

import os
import tempfile
from pathlib import Path
from typing import Callable, Optional

from .errors import ValidationError


class InstallRefusedError(ValidationError):
    """The run was refused before it changed anything."""


#: Windows marks symlinks, junctions and every other reparse point with this attribute bit.
_REPARSE_POINT = 0x400


def is_link(path: Path) -> bool:
    """True for a symlink, and on Windows for a junction or any other reparse point.

    ``Path.is_symlink()`` is False for a junction, and a junction used as an install target was
    once written straight through. A reparse point is treated as a link here, the conservative
    direction: refuse, and say so, rather than silently writing through it.
    """
    if path.is_symlink():
        return True
    try:
        attributes = getattr(os.lstat(path), "st_file_attributes", 0)
    except OSError:
        return False
    return bool(attributes & _REPARSE_POINT)


def behind_a_link(root: Path, path: Path) -> Optional[Path]:
    """The first link on the way from *root* (exclusive) down to *path*, if any."""
    current = path
    while current != root and root in current.parents:
        if is_link(current):
            return current
        current = current.parent
    return None


def assert_inside(root: Path, target: Path) -> None:
    """Refuse to write *target* unless nothing between *root* and it is a link and it stays
    inside *root*.

    Checked again here, at write time, not only while planning: a link planted between the plan
    and the write would otherwise be followed. The root itself counts: a link planted AS the
    root makes every path below it resolve "inside" it.
    """
    if is_link(root):
        raise InstallRefusedError(
            f"{root} became a link while installing; refusing to write through it.",
            remediation="Nothing more was written; check what changed the target and run this again.",
        )
    link = behind_a_link(root, target)
    if link is not None:
        raise InstallRefusedError(
            f"{link} became a link while installing; refusing to write through it.",
            remediation="Nothing more was written; check what changed the target and run this again.",
        )
    resolved_root = root.resolve()
    resolved_parent = target.parent.resolve()
    if (
        resolved_root != resolved_parent
        and resolved_root not in resolved_parent.parents
    ):
        raise InstallRefusedError(
            f"{target} resolves outside {root}; refusing to write it.",
            remediation="Nothing more was written.",
        )


def atomic_write(target: Path, root: Path, write: Callable[[Path], None]) -> None:
    """Call *write* with the path of a private temp file beside *target*, then atomically
    replace *target* with it. Refuses first if *target* is a link, or anything between *root*
    and it is, or it would resolve outside *root*.

    *write* gets a path, not an open handle, so the caller can also set the new file's mode
    (:func:`core.install._write_atomic` copies the source file's) before the replace makes it
    visible.
    """
    assert_inside(root, target)
    target.parent.mkdir(parents=True, exist_ok=True)
    assert_inside(root, target)
    if is_link(target):
        raise InstallRefusedError(
            f"{target} is a link.", remediation="Nothing more was written."
        )
    fd, tmp_name = tempfile.mkstemp(dir=target.parent, prefix=".drunken-install-")
    os.close(fd)
    tmp_path = Path(tmp_name)
    try:
        write(tmp_path)
        os.replace(tmp_name, target)
    except BaseException:
        tmp_path.unlink(missing_ok=True)
        raise
