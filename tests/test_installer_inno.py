"""Sanity checks for the Inno Setup wrapper.

Inno Setup only compiles on Windows, so these tests assert the script's
*content* invariants (mirroring ``test_package_embed``'s build-script check)
rather than running ISCC. The most important invariant: the app installs into a
user-writable location so the in-app self-update can swap ``app\\`` without
elevation.
"""

from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]


def _iss() -> str:
    return (_ROOT / "installer.iss").read_text(encoding="utf-8")


def _build_ps() -> str:
    """The single Windows build script (all distributions in one run)."""
    return (_ROOT / "build_windows.ps1").read_text(encoding="utf-8")


def _build_yml() -> str:
    return (_ROOT / ".github" / "workflows" / "build.yml").read_text(encoding="utf-8")


def test_iss_installs_per_user_writable_for_self_update():
    text = _iss()
    assert "[Setup]" in text
    # Per-user, no-elevation install so app_updater can rewrite app\ in place.
    assert "PrivilegesRequired=lowest" in text
    assert "{localappdata}" in text  # writable DefaultDirName
    assert "{autopf}" not in text  # NOT Program Files (would break self-update)
    assert "AppId=" in text


def test_iss_bundles_two_part_tree_and_versioned_output():
    text = _iss()
    assert "[Files]" in text
    assert "dist\\telegram-download-chat\\*" in text
    assert "recursesubdirs" in text
    # Output name carries the version passed via /dMyAppVersion.
    assert "{#MyAppVersion}" in text
    assert "OutputBaseFilename=telegram-download-chat-v{#MyAppVersion}-setup" in text


def test_iss_shortcut_launches_gui_with_working_dir_at_root():
    text = _iss()
    assert "[Icons]" in text
    assert "-m telegram_download_chat gui" in text
    # WorkingDir must be the install root, not app\, so the app/ dir is not the
    # process cwd (which would block the rename swap during self-update).
    assert 'WorkingDir: "{app}"' in text


def test_build_ps_is_single_entry_point_for_all_distributions():
    """One execution must produce every package: the two-part tree, the
    portable zip, the setup.exe, and the one-file .exe builds."""
    text = _build_ps()
    # The superseded per-distribution scripts must not come back.
    assert "build_windows_embed.ps1" not in text
    assert "build_windows_installer.ps1" not in text
    # Embeddable tree + app packaging.
    assert "._pth" in text and "package_embed.py" in text
    # Portable zip, installer, one-file builds.
    assert "telegram-download-chat-portable-$version.zip" in text
    assert "installer.iss" in text and "/dMyAppVersion=" in text
    assert "ISCC" in text or "iscc" in text
    assert "PyInstaller" in text
    # dist\ is cleaned once, up front: a later stage must not wipe the
    # artifacts an earlier one produced.
    assert text.count('Remove-Item -Recurse -Force "dist"') == 1


def test_build_ps_default_includes_one_file_exes():
    """A plain `.\\build_windows.ps1` must produce the single-file
    executables — the switches only narrow the build, none is required to
    get them."""
    text = _build_ps()
    assert (
        "if (-not ($Portable -or $Installer -or $OneFile)) {" in text
        and "$OneFile = $true" in text
    )
    # Inno Setup is the one optional external tool. In a default run a missing
    # ISCC must warn and skip, not abort — otherwise the exes (and zips) the
    # run already produced are lost with it. An explicit -Installer still fails.
    assert "$explicitInstaller" in text
    assert "if ($explicitInstaller) { throw $isccMissing }" in text
    # The one-file stage runs BEFORE the installer for the same reason.
    assert text.index("# Stage 3 — one-file executables") < text.index(
        "# Stage 4 — setup.exe"
    )


def test_build_ps_builds_portable_single_exe():
    """The portable distribution is also available as one self-contained .exe:
    the same PyInstaller build plus the runtime hook that points the data
    directory at data\\ next to the executable."""
    text = _build_ps()
    assert "--runtime-hook" in text
    assert "rthook_portable.py" in text
    assert "telegram-download-chat-portable-$version.exe" in text
    # --specpath moves the spec into build\, and PyInstaller resolves
    # --add-data / --icon / --runtime-hook relative to the SPEC directory —
    # so these must be absolute or the build dies with
    # "Unable to find ...\build\assets\icon.ico".
    assert "--specpath" in text
    assert "$iconPath = Join-Path $PSScriptRoot" in text
    assert '"--icon", $iconPath' in text
    assert '"--add-data", "$iconPath;assets/"' in text
    assert 'Join-Path $PSScriptRoot "hooks\\rthook_portable.py"' in text
    assert '"--icon", "assets/icon.ico"' not in text  # the relative-path bug

    hook = (_ROOT / "hooks" / "rthook_portable.py").read_text(encoding="utf-8")
    assert "TDC_DATA_DIR" in hook
    assert "sys.executable" in hook
    # setdefault: an explicit TDC_DATA_DIR must still win.
    assert "setdefault" in hook


def test_installer_ps_discovers_any_inno_setup_version():
    """ISCC discovery must glob "Inno Setup*" (7, 8, …), not hardcode 6 —
    a user with only Inno Setup 7 installed previously got 'not found'."""
    text = _build_ps()
    assert "Inno Setup*" in text
    assert "Inno Setup 6\\ISCC.exe" not in text  # the old hardcoded paths


def test_embed_ps_installs_wheels_only():
    """The embeddable interpreter cannot build sdists (its ._pth disables
    PYTHONPATH, breaking pip's build isolation → BackendUnavailable), so both
    dependency installs must be wheels-only."""
    text = (_ROOT / "build_windows.ps1").read_text(encoding="utf-8")
    installs = [line for line in text.splitlines() if "-m pip install --target" in line]
    assert installs, "expected pip install lines in build_windows.ps1"
    assert all("--only-binary=:all:" in line for line in installs)


def test_embed_ps_prebuilds_pyaes_wheel():
    """pyaes (telethon dependency) has no wheel on PyPI — the host Python must
    build one and the wheels-only install must consume it via --find-links,
    otherwise the resolver fails with 'no matching distributions: pyaes'."""
    text = (_ROOT / "build_windows.ps1").read_text(encoding="utf-8")
    assert "pip wheel pyaes" in text
    requirements_installs = [
        line
        for line in text.splitlines()
        if "-m pip install --target" in line and "requirements.txt" in line
    ]
    assert requirements_installs
    assert all("--find-links" in line for line in requirements_installs)


def test_embed_ps_compiles_gui_exe_launcher():
    """The base/portable tree ships a real GUI .exe launcher, compiled at
    build time with the .NET Framework C# compiler (present on every Windows
    box — no PyInstaller). It must be a windowed exe with the app icon that
    resolves pythonw relative to its own folder, so the tree stays portable."""
    text = (_ROOT / "build_windows.ps1").read_text(encoding="utf-8")
    assert "csc.exe" in text
    assert "/target:winexe" in text
    assert "telegram-download-chat-gui.exe" in text
    assert "win32icon" in text
    assert 'Path.Combine(root, "runtime", "python", "pythonw.exe")' in text


def test_embed_ps_builds_portable_zip_with_marker():
    """The portable zip is the base zip plus the portable.txt marker; the
    marker must never land in the dist tree itself, or the Inno installer
    (built from that tree) would turn every installed copy portable."""
    text = (_ROOT / "build_windows.ps1").read_text(encoding="utf-8")
    assert "telegram-download-chat-portable-$version.zip" in text
    assert "portable.txt" in text
    # Marker is staged in TEMP and added with -Update, not written into $dist.
    assert '"$env:TEMP\\portable.txt"' in text
    assert "-Update" in text
    assert '"$dist\\portable.txt"' not in text


def test_release_workflow_builds_and_publishes_installer():
    text = _build_yml()
    # Inno Setup must be available on the runner.
    assert "innosetup" in text.lower()
    # The installer build script is invoked.
    assert "build_windows.ps1" in text
    # The setup.exe (versioned) and the in-app update zip are released assets.
    assert "telegram-download-chat-v" in text and "-setup.exe" in text
    assert "app-" in text and ".zip" in text
    # The self-contained portable zip ships too.
    assert "telegram-download-chat-portable-" in text
