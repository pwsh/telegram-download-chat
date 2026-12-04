"""Per-type media selection and the always-skip-extensions filter."""

from unittest.mock import MagicMock

from telegram_download_chat.core.chat_config import (
    DEFAULT_CHAT_CONFIG,
    media_skip_types_from_config,
)
from telegram_download_chat.core.media import MediaMixin


def test_all_types_on_skips_nothing():
    assert media_skip_types_from_config(dict(DEFAULT_CHAT_CONFIG)) == []


def test_unchecked_types_map_to_categories():
    cfg = dict(DEFAULT_CHAT_CONFIG, media_videos=False, media_other=False)
    skip = media_skip_types_from_config(cfg)
    assert "videos" in skip
    # "Other files" also covers the minor synthetic categories.
    assert {"other", "contacts", "locations"}.issubset(set(skip))
    assert "images" not in skip


def test_legacy_skip_images_still_skips_images():
    cfg = dict(DEFAULT_CHAT_CONFIG)
    cfg.pop("media_images", None)  # older config without the per-type flags
    cfg["skip_images"] = True
    assert "images" in media_skip_types_from_config(cfg)


def _mixin(**attrs):
    d = MediaMixin.__new__(MediaMixin)
    d.logger = MagicMock()
    d.config = {"settings": {}}
    for k, v in attrs.items():
        setattr(d, k, v)
    return d


def test_resolve_skip_extensions_normalizes():
    d = _mixin(_media_skip_extensions="WEBP, .tgs , mp4")
    assert d._resolve_media_skip_extensions() == {"webp", "tgs", "mp4"}


def test_resolve_skip_extensions_empty():
    d = _mixin(_media_skip_extensions=None)
    assert d._resolve_media_skip_extensions() == set()


def test_resolve_skip_extensions_from_config():
    d = _mixin()
    d.config = {"settings": {"media_skip_extensions": "gif,webm"}}
    d._media_skip_extensions = None
    assert d._resolve_media_skip_extensions() == {"gif", "webm"}


def test_filename_extension():
    assert MediaMixin._filename_extension("photo.JPG") == "jpg"
    assert MediaMixin._filename_extension("archive.tar.gz") == "gz"
    assert MediaMixin._filename_extension("noext") == ""
    assert MediaMixin._filename_extension("") == ""


def test_repair_ignores_date_window():
    """Repair audits the whole chat: the min/max dates and last-days (the min
    date doubles as the auto-advanced only-new-messages cursor) must not be
    passed, or repair walks a sliver of history and reports COMPLETE after
    checking nothing."""
    from telegram_download_chat.core.chat_config import chat_config_to_cli_args

    cfg = dict(
        DEFAULT_CHAT_CONFIG,
        chat="@c",
        repair=True,
        until="2026-07-06",  # auto-advanced cursor
        from_date="2026-07-07",
        last_days=30,
    )
    args = chat_config_to_cli_args(cfg)
    assert "--repair" in args
    assert "--min-date" not in args
    assert "--max-date" not in args
    assert "--last-days" not in args

    # The same window IS honored for a normal resume download.
    cfg["repair"] = False
    args = chat_config_to_cli_args(cfg)
    assert "--min-date" in args and "--max-date" in args
