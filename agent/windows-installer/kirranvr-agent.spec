# PyInstaller spec - KirraNVR Desktop Agent (Windows EXE).
# Built by build-windows.ps1 in this folder; agent source sits one
# level up (..\kirranvr_agent.py) in the repo and in the BuildKit.
# -*- mode: python ; coding: utf-8 -*-

a = Analysis(
    ["..\\kirranvr_agent.py"],
    pathex=[],
    binaries=[],
    datas=[],
    hiddenimports=[],
    hookspath=[],
    runtime_hooks=[],
    excludes=[],
    noarchive=False,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name="KirraNVRAgent",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=False,          # GUI app; CLI flags still work from a terminal
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon="kirranvr.ico",
    version="version.txt",
)
