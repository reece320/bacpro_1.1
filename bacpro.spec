# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller spec for bacpro.

Build:
    pyinstaller bacpro.spec --noconfirm

Produces a single self-contained executable in dist/:
    dist/bacpro          (Linux / macOS)
    dist/bacpro.exe      (Windows)
"""

import os
import sys

block_cipher = None

ROOT = os.path.abspath(os.getcwd())


def _app_version():
    """The VERSION file: the one place the version is set (paths.app_version)."""
    with open(os.path.join(ROOT, "VERSION"), encoding="utf-8") as handle:
        return handle.read().strip()


APP_VERSION = _app_version()


def _version_resource():
    """The Windows version resource, so Explorer (Properties > Details) and
    the installer show the same version as the console (friendly-bohr
    bb27292, reading VERSION instead of server.py)."""
    try:
        from PyInstaller.utils.win32 import versioninfo as vi
    except Exception:  # noqa: BLE001 - only used on Windows
        return None
    parts = tuple(int(p) for p in (APP_VERSION.split(".") + ["0"] * 4)[:4])
    strings = [vi.StringStruct(k, v) for k, v in (
        ("CompanyName", "bacpro"),
        ("FileDescription", "bacpro BACnet and Modbus commissioning console"),
        ("FileVersion", APP_VERSION),
        ("InternalName", "bacpro"),
        ("OriginalFilename", "bacpro.exe"),
        ("ProductName", "bacpro"),
        ("ProductVersion", APP_VERSION),
    )]
    return vi.VSVersionInfo(
        ffi=vi.FixedFileInfo(filevers=parts, prodvers=parts),
        kids=[vi.StringFileInfo([vi.StringTable("040904B0", strings)]),
              vi.VarFileInfo([vi.VarStruct("Translation", [0x0409, 1200])])])

# The whole web UI is bundled next to the executable and unpacked at runtime
# into sys._MEIPASS/static (see server._static_dir()).
datas = [
    (os.path.join(ROOT, "static"), "static"),
    (os.path.join(ROOT, "assets"), "assets"),
    # The single source of the version (read by paths.app_version()).
    (os.path.join(ROOT, "VERSION"), "."),
]

hiddenimports = [
    # psutil is imported inside a try/except in bacnet/netinfo.py.  If it is
    # ever missing from the frozen build, netinfo silently falls back to a /24
    # assumption, which produces the wrong directed broadcast on a /22 or /16
    # site subnet -- and discovery then finds nothing.  Name it explicitly.
    # Collect its submodules instead of hard-coding platform names: the
    # Windows-only and POSIX-only C extensions do not both exist on either
    # platform, and a hard-coded name that is absent makes PyInstaller warn
    # (or fail under --strict) on the other OS.
    "psutil",
    "serial",
    "serial.tools",
    "serial.tools.list_ports",
    "serial.rs485",
    "serial.urlhandler",
    "serial.urlhandler.protocol_socket",
    "flask",
    "jinja2",
    "werkzeug",
]

try:
    from PyInstaller.utils.hooks import collect_submodules
    hiddenimports += collect_submodules("psutil")
except Exception:  # noqa: BLE001 - PyInstaller is always present in a build
    pass

a = Analysis(
    ["run.py"],
    pathex=[ROOT],
    binaries=[],
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[
        "tkinter",
        "matplotlib",
        "numpy",
        "pandas",
        "scipy",
        "PIL.ImageQt",
        "pytest",
    ],
    win_no_prefer_redirects=False,
    win_private_assemblies=False,
    cipher=block_cipher,
    noarchive=False,
)

pyz = PYZ(a.pure, a.zipped_data, cipher=block_cipher)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.zipfiles,
    a.datas,
    [],
    name="bacpro",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=False,          # windowed app: no console window on Windows
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=os.path.join(ROOT, "assets", "icon.ico"),
    version=_version_resource() if sys.platform == "win32" else None,
)
