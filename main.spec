from pathlib import Path
from PyInstaller.utils.hooks import collect_dynamic_libs, collect_submodules

# python-snap7 2.0.2 按包内相对路径 snap7/lib/snap7.dll 加载动态库。
snap7_binaries = collect_dynamic_libs('snap7')
if not any(Path(dest, Path(src).name) == Path('snap7/lib/snap7.dll')
           for src, dest in snap7_binaries):
    raise SystemExit('缺少 snap7/lib/snap7.dll，请检查打包环境中的 python-snap7==2.0.2。')

a = Analysis(
    ['main.py'],
    pathex=['.'],
    binaries=snap7_binaries,
    datas=[
        ('resources', 'resources'),
    ],
    hiddenimports=collect_submodules('snap7'),
    hookspath=[],
    runtime_hooks=[],
    excludes=[],
)

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name='plc上位机连接工具',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    icon='resources/ting.ico',
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    name='plc上位机连接工具',
)
