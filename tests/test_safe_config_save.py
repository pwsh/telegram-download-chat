"""Saving names must not undo settings changed while a download runs."""

import json
from unittest.mock import AsyncMock, MagicMock

import pytest
import yaml

from telegram_download_chat.core import atomic
from telegram_download_chat.core.config import ConfigMixin
from telegram_download_chat.core.entities import EntitiesMixin
from telegram_download_chat.core.hashes import DedupIndex, HashManifest


class _App(EntitiesMixin, ConfigMixin):
    def __init__(self, path):
        self.config_path = str(path)
        self.logger = MagicMock()
        self._fetched_usernames_count = self._fetched_chatnames_count = 0
        self.config = yaml.safe_load(path.read_text(encoding="utf-8"))
        self.fetch_user_name = AsyncMock(return_value="Ann")


@pytest.fixture
def config(tmp_path):
    path = tmp_path / "config.yml"
    path.write_text(
        yaml.safe_dump({"settings": {"limit": 1}, "users_map": {1: "Bob"}}),
        encoding="utf-8",
    )
    return path


def _read(path):
    return yaml.safe_load(path.read_text(encoding="utf-8"))


@pytest.mark.asyncio
async def test_new_names_are_added_to_the_current_file(config):
    app = _App(config)
    await app._get_user_display_name(7)
    # Meanwhile the user changes a setting in the app window.
    changed = _read(config)
    changed["settings"]["limit"] = 2
    config.write_text(yaml.safe_dump(changed), encoding="utf-8")

    app._save_config()
    assert _read(config) == {
        "settings": {"limit": 2},
        "users_map": {1: "Bob", 7: "Ann"},
    }


@pytest.mark.asyncio
async def test_unreadable_config_is_left_alone(config):
    app = _App(config)
    await app._get_user_display_name(7)
    config.write_text("a: [", encoding="utf-8")
    app._save_config()
    assert config.read_text(encoding="utf-8") == "a: ["


def _crash_on_replace(monkeypatch):
    def crash(*a):
        raise OSError("crash")

    monkeypatch.setattr(atomic.os, "replace", crash)


@pytest.mark.asyncio
async def test_interrupted_config_save_keeps_the_old_file(config, monkeypatch):
    app = _App(config)
    await app._get_user_display_name(7)
    before = config.read_bytes()
    _crash_on_replace(monkeypatch)
    app._save_config()
    assert config.read_bytes() == before


@pytest.mark.parametrize(
    "make, change",
    [
        (HashManifest, lambda m: m.record("a/1.zip", "ff", 1, None)),
        (DedupIndex, lambda m: m.record(5, "a/1.zip", 1)),
    ],
)
def test_interrupted_list_save_keeps_the_old_file(tmp_path, monkeypatch, make, change):
    m = make(tmp_path)
    m.path.write_text(json.dumps({"old": {}}), encoding="utf-8")
    m = make(tmp_path)
    change(m)
    _crash_on_replace(monkeypatch)
    m.save()
    assert json.loads(m.path.read_text(encoding="utf-8")) == {"old": {}}
