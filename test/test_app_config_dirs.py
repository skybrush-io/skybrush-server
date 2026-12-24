import sys
from pathlib import Path

from pytest import fixture, mark

from flockwave.gateway.app import app as gateway_app
from flockwave.proxy.app import app as proxy_app
from flockwave.server.app import app as server_app
from flockwave.server.utils.packaging import get_install_root, get_system_config_dirs


@fixture
def oxidized(monkeypatch, tmp_path: Path) -> Path:
    """Pretends that the app is packaged with PyOxidizer, with the executable in
    the ``lib`` folder of an installation in a temporary folder.

    Returns:
        the root folder of the fake installation
    """
    executable = tmp_path / "install" / "lib" / "skybrushd"
    executable.parent.mkdir(parents=True)
    executable.touch()
    monkeypatch.setattr(sys, "oxidized", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(executable))
    return (tmp_path / "install").resolve()


def test_install_root_of_unpackaged_app(monkeypatch):
    """Asks for the installation root of an app that is not packaged with
    PyOxidizer.

    Tests that there is no installation root and the default system-wide
    directories are used as they are.
    """
    monkeypatch.delattr(sys, "oxidized", raising=False)

    assert get_install_root() is None
    assert get_system_config_dirs(["/etc/app"]) == ["/etc/app"]


def test_install_root_of_oxidized_app(oxidized: Path):
    """Asks for the installation root of an app packaged with PyOxidizer.

    Tests that the root is the parent of the folder of the executable, and that
    it comes before the default system-wide directories.
    """
    assert get_install_root() == oxidized
    assert get_system_config_dirs(["/etc/app"]) == [str(oxidized), "/etc/app"]


@mark.parametrize(
    ("app", "folder_name", "default_filename"),
    [
        (server_app, "Skybrush Server", "skybrush.toml"),
        (proxy_app, "Skybrush Proxy", "skybrush-proxy.toml"),
        (gateway_app, "Skybrush Gateway", "skybrush-gateway.toml"),
    ],
)
def test_config_dirs_of_apps(app, folder_name: str, default_filename: str, oxidized):
    """Asks each app for its configuration directories while it pretends to be
    packaged with PyOxidizer.

    Tests that each app uses its own folder name for the user configuration
    directory, and that the installation root is the system-wide directory with
    the lowest priority.
    """
    user_dir = app._get_user_config_dir()
    system_dirs = app._get_system_config_dirs()

    assert user_dir is not None
    assert Path(user_dir).name == folder_name
    assert system_dirs[0] == str(oxidized)
    assert all(Path(d).name == folder_name for d in system_dirs[1:])
    assert f"{app.app_name}.toml" == default_filename
