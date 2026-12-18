# PyInstaller tarifi: tek klasörlük, konsolsuz uygulama. Kullanım: packaging/build.ps1
from PyInstaller.utils.hooks import collect_data_files

a = Analysis(
    ["launcher.py"],
    datas=collect_data_files("bilge_kagan", excludes=["**/*.py"]) + [("../LICENSE", ".")],
    hiddenimports=["uvicorn.loops.auto", "uvicorn.protocols.http.auto", "uvicorn.lifespan.on"],
    excludes=["tkinter", "pytest", "PIL", "mcp"],
)
pyz = PYZ(a.pure)
exe = EXE(
    pyz, a.scripts, exclude_binaries=True, name="BilgeKagan", console=False, icon="bilge-kagan.ico", upx=False
)
COLLECT(exe, a.binaries, a.datas, name="BilgeKagan", upx=False)
