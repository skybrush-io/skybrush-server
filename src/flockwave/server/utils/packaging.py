"""Utility functions related to distributing the server as a packaged,
preferably single-file application.
"""

import sys
from collections.abc import Sequence
from functools import lru_cache
from pathlib import Path

__all__ = (
    "get_install_root",
    "get_system_config_dirs",
    "is_oxidized",
    "is_packaged",
    "is_packaged_with_pyinstaller",
)


@lru_cache(maxsize=None)
def is_packaged() -> bool:
    """Returns whether the application is packaged."""
    return is_oxidized() or is_packaged_with_pyinstaller()


def is_oxidized() -> bool:
    """Returns whether the application is packaged with PyOxidizer."""
    return bool(getattr(sys, "oxidized", False))


def is_packaged_with_pyinstaller() -> bool:
    """Returns whether the application is packaged with PyInstaller."""
    return getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS")


def get_install_root() -> Path | None:
    """Returns the root folder of the installation of an app when it is
    packaged, or ``None`` if the app is not packaged PyOxidizer.

    The packaged executable lives in the ``lib`` subfolder of the installation,
    and the installers put the default configuration file in the root folder.
    """
    return Path(sys.executable).resolve().parent.parent if is_oxidized() else None


def get_system_config_dirs(default_dirs: Sequence[str]) -> Sequence[str]:
    """Returns the system-wide configuration directories of a server app.

    The root folder of a packaged installation comes first, followed by the
    given default directories. The configuration file that the installer puts
    into the root folder has the lowest priority among the system-wide
    configuration files.

    Args:
        default_dirs: the system-wide configuration directories that the app
            framework suggests
    """
    install_root = get_install_root()
    if install_root is None:
        return list(default_dirs)
    return [str(install_root), *default_dirs]
