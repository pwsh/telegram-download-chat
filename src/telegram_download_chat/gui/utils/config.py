"""Configuration management for the Telegram Download Chat GUI."""

import base64
import logging
from pathlib import Path
from typing import Any, Dict, Optional, TypeVar

import yaml

from telegram_download_chat.paths import ensure_app_dirs, get_app_dir

# Type variable for YAML representers
T = TypeVar("T")


def get_default_config_path() -> Path:
    """Get the path to the default config file.

    Returns:
        Path: Path to the config file
    """
    return get_app_dir() / "config.yml"


class ConfigManager:
    """Manages application configuration."""

    def __init__(self, config_path: Optional[Path] = None):
        """Initialize the config manager.

        Args:
            config_path: Optional path to the config file. If not provided, the default path will be used.
        """
        ensure_app_dirs()
        self.config_path = config_path or get_default_config_path()
        self.config: Dict[str, Any] = {"settings": {}}

    def _decode_binary(self, data: Any) -> Any:
        """Recursively decode binary data in the config."""
        if isinstance(data, dict):
            return {k: self._decode_binary(v) for k, v in data.items()}
        elif isinstance(data, list):
            return [self._decode_binary(item) for item in data]
        elif isinstance(data, str) and data.startswith("!!binary "):
            try:
                return base64.b64decode(data[9:].encode("utf-8"))
            except Exception as e:
                logging.warning(f"Failed to decode binary data: {e}")
                return data
        return data

    def load(self) -> None:
        """Load configuration from file.

        On a parse failure (e.g. a truncated file from an interrupted write)
        the last-good backup is tried before falling back to an empty config,
        so a corrupt file never silently discards the user's saved settings.
        """
        if not self.config_path.exists():
            return
        for path in (self.config_path, self.config_path.with_suffix(".yml.bak")):
            if not path.exists():
                continue
            try:
                with open(path, "r", encoding="utf-8") as f:
                    loaded = yaml.safe_load(f)
                if not isinstance(loaded, dict):
                    raise ValueError("config is not a mapping")
                self.config = self._decode_binary(loaded)
                if path != self.config_path:
                    logging.warning(
                        f"Recovered config from backup {path.name} after "
                        f"{self.config_path.name} failed to load."
                    )
                return
            except Exception as e:
                logging.error(f"Error loading config from {path}: {e}")
        # Both the primary and backup are unreadable — keep the default rather
        # than overwrite; the caller's next save() will still back up the file.
        self.config = {"settings": {}}

    def _encode_binary(self, data: Any) -> Any:
        """Recursively encode binary data in the config."""
        if isinstance(data, dict):
            return {k: self._encode_binary(v) for k, v in data.items()}
        elif isinstance(data, list):
            return [self._encode_binary(item) for item in data]
        elif isinstance(data, bytes):
            return f"!!binary {base64.b64encode(data).decode('utf-8')}"
        return data

    def save(self) -> None:
        """Save configuration to file."""
        try:
            # Ensure the directory exists
            self.config_path.parent.mkdir(parents=True, exist_ok=True)

            # Create a sanitized copy of the config
            config_to_save = {}
            for key, value in self.config.items():
                if isinstance(value, (str, int, float, bool, type(None))):
                    config_to_save[key] = value
                elif isinstance(value, (list, tuple)):
                    # Handle lists/tuples, preserving non-string items when possible
                    encoded_list = []
                    for v in value:
                        if isinstance(v, (str, int, float, bool, type(None))):
                            encoded_list.append(v)
                        elif isinstance(v, (list, dict, bytes)):
                            encoded_list.append(self._encode_binary(v))
                        else:
                            # Try to convert to string as a fallback
                            try:
                                encoded_list.append(str(v))
                            except Exception:
                                pass  # Skip items that can't be converted
                    config_to_save[key] = encoded_list
                elif isinstance(value, dict):
                    # Recursively process dictionaries
                    config_to_save[key] = self._encode_binary(value)
                elif isinstance(value, bytes):
                    # Handle binary data
                    config_to_save[key] = (
                        f"!!binary {base64.b64encode(value).decode('utf-8')}"
                    )
                else:
                    # Try to convert to string as a fallback
                    try:
                        config_to_save[key] = str(value)
                    except Exception as e:
                        logging.warning(f"Could not serialize {key}: {e}")

            # Serialize first so a dump error never touches the real file.
            payload = yaml.dump(
                config_to_save,
                default_flow_style=False,
                allow_unicode=True,
                sort_keys=False,
            )

            # Back up the last known-good config *before* overwriting it, so a
            # crash or a bad write is always recoverable (config.yml.bak).
            if self.config_path.exists():
                try:
                    import shutil

                    shutil.copy2(
                        self.config_path, self.config_path.with_suffix(".yml.bak")
                    )
                except Exception as backup_error:
                    logging.warning(f"Could not back up config: {backup_error}")

            # Atomic write: fully write a temp file, then replace the target in
            # one step. A kill/crash mid-write leaves the old file intact rather
            # than a truncated (empty) config — the previous open("w") mode
            # truncated the real file immediately and could lose everything.
            import os

            tmp_path = self.config_path.with_suffix(".yml.tmp")
            with open(tmp_path, "w", encoding="utf-8") as f:
                f.write(payload)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp_path, self.config_path)

        except Exception as e:
            logging.error(f"Error saving config to {self.config_path}: {e}")

    def get(self, key: str, default: Any = None) -> Any:
        """Get a configuration value.

        Args:
            key: Configuration key in dot notation (e.g., 'settings.api_id')
            default: Default value if key is not found

        Returns:
            The configuration value or default if not found
        """
        keys = key.split(".")
        value = self.config

        try:
            for k in keys:
                value = value[k]
            return value
        except (KeyError, TypeError):
            return default

    def set(self, key: str, value: Any) -> None:
        """Set a configuration value.

        Args:
            key: Configuration key in dot notation (e.g., 'settings.api_id')
            value: Value to set
        """
        keys = key.split(".")
        current = self.config

        for k in keys[:-1]:
            if k not in current or not isinstance(current[k], dict):
                current[k] = {}
            current = current[k]

        current[keys[-1]] = value
