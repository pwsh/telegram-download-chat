"""Tests for headless batch mode (--batch) and the shared chat-config module.

The GUI saves one configuration per chat (``form_settings.chats``); --batch
replays them without a display: same config→CLI-args mapping
(``core.chat_config.chat_config_to_cli_args``), one sequential download per
enabled chat.
"""

import json
from unittest.mock import AsyncMock, MagicMock

import pytest

from telegram_download_chat.cli import run_batch
from telegram_download_chat.cli.arguments import parse_args
from telegram_download_chat.core.chat_config import (
    DEFAULT_CHAT_CONFIG,
    chat_config_to_cli_args,
    enabled_chat_configs,
    load_chat_configs,
)

# ---------------------------------------------------------------------------
# CLI flag parsing
# ---------------------------------------------------------------------------


def test_parse_args_batch_flag_variants():
    assert parse_args(["chat"]).batch is None
    assert parse_args(["--batch"]).batch == ""
    assert parse_args(["--batch", "chats.json"]).batch == "chats.json"


# ---------------------------------------------------------------------------
# Config → CLI args mapping
# ---------------------------------------------------------------------------


def test_chat_config_to_cli_args_full_mapping(tmp_path):
    cfg = dict(
        DEFAULT_CHAT_CONFIG,
        chat="@chan",
        output_dir=str(tmp_path),
        limit=100,
        last_days=7,
        overwrite=True,
        media=True,
        media_max_size_mb=50,
        skip_images=True,
        html=True,
        comments=True,
        comments_limit=10,
    )
    args_list = chat_config_to_cli_args(cfg)
    assert args_list[0] == "@chan"
    out = args_list[args_list.index("--output") + 1]
    assert out.startswith(str(tmp_path)) and out.endswith("messages.json")
    for flag in ("--limit", "--last-days", "--overwrite", "--media", "--html"):
        assert flag in args_list
    assert args_list[args_list.index("--media-max-size-mb") + 1] == "50"
    assert args_list[args_list.index("--media-skip-types") + 1] == "images"
    assert args_list[args_list.index("--comments-limit") + 1] == "10"

    # The mapping round-trips through the real CLI parser.
    parsed = parse_args(args_list)
    assert parsed.chat == "@chan"
    assert parsed.media and parsed.overwrite and parsed.export_html
    assert parsed.media_max_size_mb == 50.0
    assert parsed.media_skip_types == "images"
    assert parsed.comments_limit == 10


def test_chat_config_minimal_defaults():
    args_list = chat_config_to_cli_args({"chat": "@c"})
    assert args_list == ["@c", "--sort", "asc"]


def test_enabled_chat_configs_filters():
    configs = [
        {"chat": "@a"},
        {"chat": "@b", "enabled": False},
        {"chat": "   "},
        "not-a-dict",
        {"chat": "@c", "enabled": True},
    ]
    runnable = enabled_chat_configs(configs)
    assert [c["chat"] for c in runnable] == ["@a", "@c"]


# ---------------------------------------------------------------------------
# Loading configurations
# ---------------------------------------------------------------------------


def test_load_from_app_config():
    app_config = {"form_settings": {"chats": [{"chat": "@x"}]}}
    assert load_chat_configs(None, app_config) == [{"chat": "@x"}]


def test_load_from_app_config_without_chats_errors():
    with pytest.raises(ValueError, match="Open the GUI once"):
        load_chat_configs(None, {"form_settings": {}})


@pytest.mark.parametrize(
    "payload",
    [
        [{"chat": "@x"}],
        {"chats": [{"chat": "@x"}]},
        {"form_settings": {"chats": [{"chat": "@x"}]}},
    ],
)
def test_load_from_json_file_shapes(tmp_path, payload):
    file = tmp_path / "chats.json"
    file.write_text(json.dumps(payload), encoding="utf-8")
    assert load_chat_configs(str(file), None) == [{"chat": "@x"}]


def test_load_from_missing_or_invalid_file(tmp_path):
    with pytest.raises(ValueError, match="Cannot read"):
        load_chat_configs(str(tmp_path / "nope.json"), None)

    bad = tmp_path / "bad.json"
    bad.write_text("{not json", encoding="utf-8")
    with pytest.raises(ValueError, match="not valid JSON"):
        load_chat_configs(str(bad), None)

    wrong_shape = tmp_path / "shape.json"
    wrong_shape.write_text('"just a string"', encoding="utf-8")
    with pytest.raises(ValueError, match="list of chat configurations"):
        load_chat_configs(str(wrong_shape), None)


# ---------------------------------------------------------------------------
# run_batch end to end (download layer mocked)
# ---------------------------------------------------------------------------


class _DummyCtx:
    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False


def _make_downloader(chats):
    downloader = MagicMock()
    downloader.config = {"form_settings": {"chats": chats}}
    downloader.logger = MagicMock()
    return downloader


@pytest.mark.asyncio
async def test_run_batch_downloads_each_enabled_chat(tmp_path, monkeypatch):
    from telegram_download_chat.cli import commands

    calls = []

    async def fake_download(downloader, sub_args, downloads_dir):
        # Record the per-chat args and the downloader knob active during
        # this chat's download.
        calls.append((sub_args, downloader._media_max_size_mb))
        return {"chat_id": sub_args.chat}

    monkeypatch.setattr(commands, "download", AsyncMock(side_effect=fake_download))

    downloader = _make_downloader(
        [
            {"chat": "@one", "media": True, "media_max_size_mb": 5},
            {"chat": "@two", "enabled": False},
            {"chat": "@three", "limit": 9},
        ]
    )
    args = parse_args(["--batch"])

    rc = await run_batch(_DummyCtx(), downloader, args, tmp_path)

    assert rc == 0
    assert [a.chat for a, _ in calls] == ["@one", "@three"]
    assert calls[0][0].media is True
    assert calls[1][0].limit == 9
    # Per-chat downloader knobs applied per chat: 5 MB for @one, unset after.
    assert calls[0][1] == 5.0
    assert calls[1][1] is None


@pytest.mark.asyncio
async def test_run_batch_from_json_file(tmp_path, monkeypatch):
    from telegram_download_chat.cli import commands

    monkeypatch.setattr(
        commands, "download", AsyncMock(return_value={"chat_id": "@solo"})
    )

    file = tmp_path / "chats.json"
    file.write_text(json.dumps({"chats": [{"chat": "@solo"}]}), encoding="utf-8")

    downloader = _make_downloader([])
    args = parse_args(["--batch", str(file)])

    rc = await run_batch(_DummyCtx(), downloader, args, tmp_path)
    assert rc == 0
    assert commands.download.await_count == 1


@pytest.mark.asyncio
async def test_run_batch_no_chats_errors(tmp_path):
    downloader = _make_downloader([])
    args = parse_args(["--batch"])
    rc = await run_batch(_DummyCtx(), downloader, args, tmp_path)
    assert rc == 1
    assert downloader.logger.error.called


@pytest.mark.asyncio
async def test_run_batch_reports_download_errors(tmp_path, monkeypatch):
    from telegram_download_chat.cli import commands

    monkeypatch.setattr(commands, "download", AsyncMock(return_value={"error": "boom"}))
    downloader = _make_downloader([{"chat": "@x"}])
    args = parse_args(["--batch"])
    rc = await run_batch(_DummyCtx(), downloader, args, tmp_path)
    assert rc == 1
