# -*- mode: python ; coding: utf-8 -*-
a = Analysis(
    ['run_desktop.py'],
    pathex=[],
    binaries=[],
    datas=[('app/static', 'static')],
    hiddenimports=[],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
    noarchive=False,
)
pyz = PYZ(a.pure)
exe = EXE(
    pyz, a.scripts, [],
    exclude_binaries=True,
    name='gift_ledger',
    debug=False,
    strip=False,
    upx=True,
    console=False,
    version='version_info.txt',
)
coll = COLLECT(
    exe, a.binaries, a.datas,
    strip=False, upx=True, upx_exclude=[],
    name='gift_ledger',
)
