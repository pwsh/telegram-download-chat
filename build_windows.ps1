# Single-command Windows build: every distribution package in one run.
#
# Produces (in dist\):
#   telegram-download-chat-base-<version>.zip      -> portable tree, %APPDATA% data
#   telegram-download-chat-portable-<version>.zip  -> same tree + portable.txt (self-contained)
#   telegram-download-chat-v<version>-setup.exe    -> Inno Setup per-user installer
#   app-<version>.zip                              -> tiny in-app update payload
#   telegram-download-chat.exe                     -> one-file build (%APPDATA% data)
#   telegram-download-chat-portable-<version>.exe  -> one-file build, data beside the .exe
#
# The base tree is two-part on purpose: runtime\ (embeddable CPython + all
# third-party packages + launchers) changes only when Python or a dependency is
# bumped, while app\ (our source only) is replaced wholesale by app-<version>.zip
# via scripts\package_embed.py — so a normal release update is ~150 KB instead of
# re-shipping the ~100 MB runtime.
#
# Usage:
#   .\build_windows.ps1                 # everything, including both .exe files
#   .\build_windows.ps1 -Portable       # base + portable zips only
#   .\build_windows.ps1 -Installer      # base zips + setup.exe
#   .\build_windows.ps1 -OneFile        # single-.exe builds only
# The switches only NARROW the build — none is needed to get the single-file
# executables. They combine; the installer implies the tree it wraps.
#
# Requires: a host Python on PATH (py or python). Inno Setup 6 or newer
# (https://jrsoftware.org/isdl.php) is needed only for the setup.exe; a
# default run warns and skips that one stage if it is not installed, so the
# zips and executables are still produced.

[CmdletBinding()]
param(
    [switch]$Portable,
    [switch]$Installer,
    [switch]$OneFile
)

$ErrorActionPreference = "Stop"

# No switch given = build every distribution, one-file executables included.
# The switches only *narrow* the build; none is needed to get a single-file exe.
$explicitInstaller = $PSBoundParameters.ContainsKey("Installer")
if (-not ($Portable -or $Installer -or $OneFile)) {
    $Portable = $true; $Installer = $true; $OneFile = $true
}
# The installer wraps the embeddable tree, so that tree is always built for it.
$buildTree = $Portable -or $Installer
$warnings = @()

# --- Python version for the embeddable runtime (pin: deps' .pyd are ABI-locked) ---
$pyVersion = "3.12.8"
$pyTag = "312"
$embedUrl = "https://www.python.org/ftp/python/$pyVersion/python-$pyVersion-embed-amd64.zip"

$dist = "dist\telegram-download-chat"
$runtime = "$dist\runtime"
$pyDir = "$runtime\python"
$siteDir = "$runtime\site-packages"
$appDir = "$dist\app"

# --- Host Python: builds the pyaes wheel and resolves the version ---------
if (Get-Command "py" -ErrorAction SilentlyContinue) {
    $hostPy = "py"; $hostPyPre = @("-3")
} elseif (Get-Command "python" -ErrorAction SilentlyContinue) {
    $hostPy = "python"; $hostPyPre = @()
} else {
    throw "A host Python (py or python on PATH) is required to build."
}

# --- Clean once, here: every stage below appends to dist\ ------------------
Write-Host "Building Windows distributions..." -ForegroundColor Cyan
if (Test-Path "dist") { Remove-Item -Recurse -Force "dist" -ErrorAction SilentlyContinue }
if (Test-Path "build") { Remove-Item -Recurse -Force "build" -ErrorAction SilentlyContinue }
New-Item -ItemType Directory -Force -Path "dist" | Out-Null

# --- Resolve the version once, shared by every artifact name --------------
$version = $env:SETUPTOOLS_SCM_PRETEND_VERSION
if (-not $version) {
    $version = & $hostPy @hostPyPre -c "import sys; sys.path.insert(0,'src'); from telegram_download_chat import __version__; print(__version__)"
}
$version = "$version".Trim()
if (-not $version) { throw "Could not resolve the application version." }
Write-Host "Version: $version"

# =========================================================================
# Stage 1 — embeddable base tree (runtime\ + app\ + launchers)
# =========================================================================
if ($buildTree) {
    New-Item -ItemType Directory -Force -Path $pyDir, $siteDir, $appDir | Out-Null

    # --- Base part 1: embeddable CPython ---
    Write-Host "Downloading embeddable Python $pyVersion..."
    $embedZip = "$env:TEMP\python-embed-$pyVersion.zip"
    Invoke-WebRequest -Uri $embedUrl -OutFile $embedZip
    Expand-Archive -Path $embedZip -DestinationPath $pyDir -Force

    # Point the embeddable interpreter at our site-packages and the app/ dir.
    # Paths are relative to runtime\python\.
    $pth = @(
        "python$pyTag.zip",
        ".",
        "..\site-packages",
        "..\..\app",
        "import site"
    ) -join "`r`n"
    Set-Content -Path "$pyDir\python$pyTag._pth" -Value $pth -Encoding ascii

    # --- Base part 2: all third-party packages into site-packages (pip --target) ---
    Write-Host "Installing dependencies into site-packages..."
    $getPip = "$env:TEMP\get-pip.py"
    Invoke-WebRequest -Uri "https://bootstrap.pypa.io/get-pip.py" -OutFile $getPip
    & "$pyDir\python.exe" $getPip --no-warn-script-location
    # Install the project's runtime + GUI deps (not the project source itself; that
    # lives in the updatable app/ part).
    #
    # Wheels only: the embeddable interpreter's ._pth file puts it in isolated
    # mode where PYTHONPATH is ignored — which is exactly how pip's build
    # isolation exposes setuptools to a source build, so ANY sdist fails with
    # "BackendUnavailable: Cannot import 'setuptools.build_meta'". --only-binary
    # also makes pip pick the newest release that HAS a wheel instead of a
    # just-published sdist.
    #
    # One dependency has no wheel on PyPI at all: pyaes (required by telethon;
    # pure Python, published sdist-only). Build its wheel with the host Python —
    # which, unlike the embeddable one, can build sdists — and hand it to the
    # wheels-only install via --find-links.
    $wheelDir = "$env:TEMP\tdc-wheels"
    New-Item -ItemType Directory -Force -Path $wheelDir | Out-Null
    & $hostPy @hostPyPre -m pip wheel pyaes --no-deps -w $wheelDir
    if ($LASTEXITCODE -ne 0) { throw "Failed to build the pyaes wheel with the host Python." }

    # requirements.txt is the single install list (base deps + the gui/export
    # extras the shipped GUI needs), so the bundled versions are pinned in one
    # place instead of drifting between two pip invocations.
    & "$pyDir\python.exe" -m pip install --target $siteDir --only-binary=:all: --find-links $wheelDir -r requirements.txt
    if ($LASTEXITCODE -ne 0) { throw "Failed to install dependencies into the embeddable runtime." }

    # --- Base part 3: launchers ---
    Write-Host "Writing launchers..."
    # CLI (console): pass through all args.
    Set-Content -Path "$dist\telegram-download-chat.cmd" -Encoding ascii -Value @'
@echo off
"%~dp0runtime\python\python.exe" -m telegram_download_chat %*
'@
    # GUI (no console window): launch via pythonw through a .vbs shim.
    Set-Content -Path "$dist\telegram-download-chat-gui.vbs" -Encoding ascii -Value @'
Set sh = CreateObject("WScript.Shell")
base = Left(WScript.ScriptFullName, InStrRev(WScript.ScriptFullName, "\"))
sh.Run """" & base & "runtime\python\pythonw.exe"" -m telegram_download_chat gui", 0, False
'@

    # GUI .exe launcher: a real double-clickable, pinnable executable with the app
    # icon. Compiled here with the C# compiler that ships in every Windows .NET
    # Framework install (no PyInstaller, no extra build dependency); it starts
    # runtime\python\pythonw.exe -m telegram_download_chat gui relative to its own
    # folder, so it works wherever the tree is extracted (portable included).
    Write-Host "Compiling GUI exe launcher..."
    $launcherSrc = "$env:TEMP\tdc-launcher.cs"
    Set-Content -Path $launcherSrc -Encoding ascii -Value @'
using System;
using System.Diagnostics;
using System.IO;
using System.Windows.Forms;

static class Launcher
{
    [STAThread]
    static int Main(string[] args)
    {
        string root = AppDomain.CurrentDomain.BaseDirectory;
        string python = Path.Combine(root, "runtime", "python", "pythonw.exe");
        if (!File.Exists(python))
        {
            MessageBox.Show(
                "Cannot find runtime\\python\\pythonw.exe next to this launcher.\n" +
                "Keep the launcher inside its installation folder.",
                "telegram-download-chat",
                MessageBoxButtons.OK,
                MessageBoxIcon.Error);
            return 1;
        }
        string arguments = "-m telegram_download_chat gui";
        foreach (string a in args)
        {
            arguments += " \"" + a.Replace("\"", "\\\"") + "\"";
        }
        try
        {
            ProcessStartInfo psi = new ProcessStartInfo(python, arguments);
            psi.UseShellExecute = false;
            psi.WorkingDirectory = root;
            Process.Start(psi);
        }
        catch (Exception e)
        {
            MessageBox.Show(
                "Failed to start the application:\n" + e.Message,
                "telegram-download-chat",
                MessageBoxButtons.OK,
                MessageBoxIcon.Error);
            return 1;
        }
        return 0;
    }
}
'@
    $csc = @(
        (Join-Path $env:WINDIR "Microsoft.NET\Framework64\v4.0.30319\csc.exe"),
        (Join-Path $env:WINDIR "Microsoft.NET\Framework\v4.0.30319\csc.exe")
    ) | Where-Object { Test-Path $_ } | Select-Object -First 1
    if (-not $csc) {
        throw "csc.exe (.NET Framework C# compiler, part of Windows) not found - required to build the GUI exe launcher."
    }
    & $csc /nologo /target:winexe "/out:$dist\telegram-download-chat-gui.exe" /r:System.Windows.Forms.dll "/win32icon:assets\icon.ico" $launcherSrc
    if ($LASTEXITCODE -ne 0) { throw "Failed to compile the GUI exe launcher." }
    Remove-Item $launcherSrc

    # --- App part: build app-<version>.zip and unpack it into the base tree ---
    Write-Host "Packaging app version $version..."
    & "$pyDir\python.exe" scripts\package_embed.py build-app "src\telegram_download_chat" --version "$version" --output-dir "dist"
    Expand-Archive -Path "dist\app-$version.zip" -DestinationPath $appDir -Force

    # --- Base installer: zip the whole first-install tree ---
    Write-Host "Zipping base installer..."
    Compress-Archive -Path "$dist\*" -DestinationPath "dist\telegram-download-chat-base-$version.zip" -Force
}

# =========================================================================
# Stage 2 — portable zip (base tree + portable-mode marker)
# =========================================================================
if ($Portable) {
    # The marker is added to the zip only — never to the dist tree itself — so
    # the Inno Setup installer built from that tree stays a normal per-user
    # (%APPDATA%) install.
    Write-Host "Zipping portable variant..."
    $portableZip = "dist\telegram-download-chat-portable-$version.zip"
    Copy-Item "dist\telegram-download-chat-base-$version.zip" $portableZip -Force
    $marker = "$env:TEMP\portable.txt"
    Set-Content -Path $marker -Encoding ascii -Value @'
# Portable mode marker for telegram-download-chat.
# While this file sits next to the launchers, all application data
# (config.yml, session, logs, downloads) is stored in the "data" folder
# beside it instead of the per-user location (%APPDATA%).
# To use a different data folder, put its path on the first non-comment line.
'@
    Compress-Archive -Path $marker -Update -DestinationPath $portableZip
    Remove-Item $marker
}

# =========================================================================
# Stage 3 — one-file executables (PyInstaller): standard + portable
# =========================================================================
if ($OneFile) {
    # Two single-.exe builds from the same toolchain. Neither has the two-part
    # tree's updatable app\ part (every release re-ships the whole binary), so
    # they are convenience downloads rather than the primary distribution.
    Write-Host "Building one-file executables..."
    if (-not (Test-Path -Path ".venv")) {
        & $hostPy @hostPyPre -m venv .venv
        if ($LASTEXITCODE -ne 0) { throw "Failed to create the .venv virtual environment." }
    }
    $venvPy = ".venv\Scripts\python.exe"
    & $venvPy -m pip install --upgrade pip
    & $venvPy -m pip install -e ".[gui,export]"
    & $venvPy -m pip install pyinstaller
    if ($LASTEXITCODE -ne 0) { throw "Failed to install one-file build dependencies." }

    # --specpath keeps PyInstaller's generated .spec inside build\ instead of
    # littering (and going stale in) the repo root. It also makes PyInstaller
    # resolve --add-data / --icon / --runtime-hook paths relative to the SPEC
    # directory, so these must be absolute or they resolve under build\.
    $iconPath = Join-Path $PSScriptRoot "assets\icon.ico"
    $pyiCommon = @(
        "--onefile",
        "--windowed",
        "--distpath", "dist",
        "--specpath", "build",
        "--icon", $iconPath,
        "--add-data", "$iconPath;assets/",
        "--hidden-import", "telegram_download_chat.core",
        "--hidden-import", "telegram_download_chat.paths",
        "--noconfirm"
    )

    # Standard build: application data lives in the per-user location
    # (%APPDATA%\telegram-download-chat), like any installed app.
    & $venvPy -m PyInstaller @pyiCommon `
        --name "telegram-download-chat" `
        --workpath "build\onefile" `
        "launcher.py"
    if (-not (Test-Path -Path "dist\telegram-download-chat.exe")) {
        throw "One-file build failed: dist\telegram-download-chat.exe not found."
    }

    # Portable build: the same program with hooks\rthook_portable.py compiled
    # in, which points the data directory at data\ next to the .exe — a
    # genuinely single-file portable app (no zip to extract, nothing written
    # outside its own folder).
    Write-Host "Building portable one-file executable..."
    & $venvPy -m PyInstaller @pyiCommon `
        --name "telegram-download-chat-portable-$version" `
        --workpath "build\portable-exe" `
        --runtime-hook (Join-Path $PSScriptRoot "hooks\rthook_portable.py") `
        "launcher.py"
    if (-not (Test-Path -Path "dist\telegram-download-chat-portable-$version.exe")) {
        throw "Portable one-file build failed: the .exe was not produced."
    }
}

# =========================================================================
# Stage 4 — setup.exe (Inno Setup wrapper around the base tree)
# =========================================================================
if ($Installer) {
    # Locate ISCC: PATH first, then any "Inno Setup <N>" folder under either
    # Program Files root (newest version wins, so Inno Setup 7 beats 6).
    $iscc = (Get-Command "ISCC.exe" -ErrorAction SilentlyContinue).Source
    if (-not $iscc) {
        $candidates = foreach ($root in @($env:ProgramFiles, ${env:ProgramFiles(x86)})) {
            if ($root) {
                Get-Item -Path (Join-Path $root "Inno Setup*\ISCC.exe") -ErrorAction SilentlyContinue
            }
        }
        $iscc = $candidates |
            Sort-Object FullName -Descending |
            Select-Object -First 1 -ExpandProperty FullName
    }
    $isccMissing = "Inno Setup (ISCC.exe) not found on PATH or under Program Files\Inno Setup*. Install it from https://jrsoftware.org/isdl.php"
    if (-not $iscc) {
        # Only a hard error when the installer was asked for by name. In a
        # default "build everything" run, Inno Setup is the one optional
        # external tool — skip it with a warning rather than discarding the
        # zips and executables the run already produced.
        if ($explicitInstaller) { throw $isccMissing }
        Write-Warning $isccMissing
        $warnings += "setup.exe skipped: Inno Setup not installed"
        $Installer = $false
    } else {
        Write-Host "Compiling installer with $iscc..."
        & $iscc "/dMyAppVersion=$version" (Join-Path $PSScriptRoot "installer.iss")
        if ($LASTEXITCODE -ne 0) { throw "Inno Setup failed to compile the installer." }
    }
}

# =========================================================================
Write-Host "Done!" -ForegroundColor Green
if ($buildTree) {
    Write-Host "  First install: dist\telegram-download-chat-base-$version.zip"
    Write-Host "  Update:        dist\app-$version.zip"
}
if ($Portable) {
    Write-Host "  Portable:      dist\telegram-download-chat-portable-$version.zip"
}
if ($Installer) {
    Write-Host "  Installer:     dist\telegram-download-chat-v$version-setup.exe"
}
if ($OneFile) {
    Write-Host "  One-file exe:  dist\telegram-download-chat.exe"
    Write-Host "  Portable exe:  dist\telegram-download-chat-portable-$version.exe"
}
foreach ($w in $warnings) { Write-Warning $w }
