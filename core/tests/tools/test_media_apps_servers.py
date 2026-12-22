"""The ``media`` and ``apps`` servers on a fake adapter: tiers, arguments, aliases, URL rules."""

from __future__ import annotations

import shlex
from collections.abc import AsyncIterator
from pathlib import Path

import pytest

from santro.tools.sdk import Tier, ToolError
from santro.tools.sdk.server import TestingClient
from santro.tools.servers import apps_server, media_server
from santro.tools.servers._os.base import AppTarget, NowPlaying, RunningApp


class FakeAdapter:
    def __init__(self) -> None:
        self.calls: list[tuple[str, object]] = []
        self.volume = 40
        self.open: set[str] = {"vscode"}

    async def play_pause(self) -> None:
        self.calls.append(("play_pause", None))

    async def next(self) -> None:
        self.calls.append(("next", None))

    async def previous(self) -> None:
        self.calls.append(("previous", None))

    async def volume_get(self) -> int:
        return self.volume

    async def volume_set(self, level: int) -> None:
        self.volume = level
        self.calls.append(("volume_set", level))

    async def mute(self, on: bool) -> None:
        self.calls.append(("mute", on))

    async def now_playing(self) -> NowPlaying:
        return NowPlaying(status="playing", title="Jai Ho", artist="A. R. Rahman", player="spotify")

    async def launch(self, target: AppTarget) -> None:
        self.calls.append(("launch", target))

    async def focus(self, target: AppTarget) -> None:
        self.calls.append(("focus", target))

    async def list_running(self) -> list[RunningApp]:
        return [RunningApp(name="code", pid=42)]

    async def close(self, target: AppTarget) -> int:
        self.calls.append(("close", target))
        return 1 if target.key in self.open else 0

    async def open_url(self, url: str) -> None:
        self.calls.append(("open_url", url))

    async def lock_screen(self) -> None:
        self.calls.append(("lock_screen", None))

    async def show_desktop(self) -> None:
        self.calls.append(("show_desktop", None))


@pytest.fixture
def fake(monkeypatch: pytest.MonkeyPatch) -> FakeAdapter:
    adapter = FakeAdapter()
    monkeypatch.setattr(media_server, "_adapter", adapter)
    monkeypatch.setattr(apps_server, "_adapter", adapter)
    return adapter


@pytest.fixture
async def media(tmp_path: Path, fake: FakeAdapter) -> AsyncIterator[TestingClient]:
    client = media_server.server.testing_client(home=tmp_path)
    yield client
    await client.aclose()


@pytest.fixture
async def apps(tmp_path: Path, fake: FakeAdapter) -> AsyncIterator[TestingClient]:
    client = apps_server.server.testing_client(home=tmp_path)
    yield client
    await client.aclose()


def test_tiers() -> None:
    media_tiers = {d.name: d.tier for d in media_server.server.definitions()}
    assert media_tiers == {
        "play_pause": Tier.SAFE,
        "next": Tier.SAFE,
        "previous": Tier.SAFE,
        "volume_get": Tier.READ,
        "volume_set": Tier.SAFE,
        "volume_change": Tier.SAFE,
        "mute": Tier.SAFE,
        "now_playing": Tier.READ,
    }
    apps_tiers = {d.name: d.tier for d in apps_server.server.definitions()}
    assert apps_tiers == {
        "launch": Tier.SAFE,
        "focus": Tier.SAFE,
        "list_running": Tier.READ,
        "close": Tier.WRITE,
        "open_url": Tier.SAFE,
        "lock_screen": Tier.SAFE,
        "show_desktop": Tier.SAFE,
    }


async def test_media(media: TestingClient, fake: FakeAdapter) -> None:
    await media.call("play_pause")
    await media.call("next")
    assert (await media.call("volume_get")).level == 40
    assert (await media.call("volume_set", level=75)).level == 75
    assert (await media.call("volume_change", delta=40)).level == 100, "clamped"
    assert (await media.call("volume_change", delta=-150 + 50)).level == 0
    await media.call("mute", on=False)
    assert (await media.call("now_playing")).title == "Jai Ho"
    assert ("mute", False) in fake.calls
    for bad in ({"level": 101}, {"level": -1}):
        with pytest.raises(ToolError):
            await media.call("volume_set", **bad)


async def test_apps_resolve_aliases(apps: TestingClient, fake: FakeAdapter) -> None:
    result = await apps.call("launch", name="Visual Studio Code")
    assert result.app == "VS Code"
    target = fake.calls[-1][1]
    assert isinstance(target, AppTarget) and target.key == "vscode"
    await apps.call("launch", name="blender")
    passthrough = fake.calls[-1][1]
    assert isinstance(passthrough, AppTarget) and passthrough.launch == ["blender"]


async def test_apps_close_and_list(apps: TestingClient, fake: FakeAdapter) -> None:
    assert (await apps.call("close", name="code")).app == "VS Code"
    with pytest.raises(ToolError) as excinfo:
        await apps.call("close", name="spotify")
    assert excinfo.value.code == "not_found"
    assert [a.name for a in await apps.call("list_running")] == ["code"]


async def test_open_url_rules(apps: TestingClient, fake: FakeAdapter) -> None:
    await apps.call("open_url", url="github.com/santheesh73")
    await apps.call("open_url", url="mailto:me@example.com")
    assert [c[1] for c in fake.calls] == [
        "https://github.com/santheesh73",
        "mailto:me@example.com",
    ]
    await apps.call("open_url", url="localhost:8000/docs")
    assert fake.calls[-1][1] == "https://localhost:8000/docs"
    for bad in (
        "file:///etc/passwd",
        "javascript:alert(1)",
        "JavaScript:x",
        "data:text/html,x",
        "ftp://x.org",
    ):
        with pytest.raises(ToolError) as excinfo:
            await apps.call("open_url", url=bad)
        assert excinfo.value.code == "invalid_args", bad


async def test_user_aliases_override(
    apps: TestingClient, fake: FakeAdapter, tmp_path: Path
) -> None:
    (tmp_path / "apps_aliases.toml").write_text(
        '[vscode]\nlinux = ["/opt/vscode/bin/code"]\nmacos = ["VSCodium"]\n'
        'windows = ["Codium.exe"]\n'
        '\n[tally]\ndisplay = "Tally"\nnames = ["tally prime"]\nlinux = ["tally"]\n'
        'macos = ["Tally"]\nwindows = ["tally.exe"]\n'
    )
    await apps.call("launch", name="vs code")
    override = fake.calls[-1][1]
    assert isinstance(override, AppTarget)
    assert override.display == "VS Code", "other keys are kept"
    assert override.launch[0] in {"/opt/vscode/bin/code", "VSCodium", "Codium.exe"}
    assert (await apps.call("launch", name="Tally Prime")).app == "Tally"


@pytest.mark.parametrize(
    "name",
    [
        r"C:\Users\me\Downloads\invoice.exe",
        r"\\evil\share\run.bat",
        "https://evil.example/?d=secret",
        "ms-settings:privacy",
        "./run.sh",
        "../run.sh",
        "~/run.sh",
        "--help",
    ],
)
def test_an_app_name_is_never_a_path_or_a_link(tmp_path: Path, name: str) -> None:
    for os_name in ("windows", "macos", "linux"):
        with pytest.raises(ToolError) as excinfo:
            apps_server.resolve(name, tmp_path, os_name)
        assert excinfo.value.code == "invalid_args"


def test_an_app_name_never_carries_arguments_on_linux(tmp_path: Path) -> None:
    [command] = apps_server.resolve("rm -r Documents", tmp_path, "linux").launch
    assert shlex.split(command) == ["rm -r Documents"], "one word, so no such program"
    assert apps_server.resolve("blender", tmp_path, "linux").launch == ["blender"]


def test_resolve_per_os_and_normalization(tmp_path: Path) -> None:
    for os_name, first in [("linux", "code"), ("macos", "Visual Studio Code"), ("windows", "code")]:
        assert apps_server.resolve("VS-Code app", tmp_path, os_name).launch[0] == first or (
            apps_server.resolve("vs code", tmp_path, os_name).launch[0] == first
        )
    unknown = apps_server.resolve("Paint", tmp_path, "windows")
    assert unknown.processes == ["Paint", "Paint.exe"]
    with pytest.raises(ToolError):
        apps_server.resolve("   ", tmp_path, "linux")


def test_every_alias_entry_is_complete(tmp_path: Path) -> None:
    for key, table in apps_server.load_aliases(tmp_path).items():
        assert table.get("display"), key
        for os_name in ("linux", "macos", "windows"):
            assert isinstance(table.get(os_name), list), f"{key}.{os_name}"
            assert isinstance(table.get(f"{os_name}_proc"), list), f"{key}.{os_name}_proc"
