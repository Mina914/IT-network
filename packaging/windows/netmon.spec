# PyInstaller recipe for NetMon.exe (one folder: starts fast, fewer antivirus false alarms).
#   pyinstaller --noconfirm packaging/windows/netmon.spec
# Output: dist/NetMon/NetMon.exe
import sys
from pathlib import Path

from PyInstaller.utils.hooks import collect_data_files, collect_submodules

ROOT = Path(SPECPATH).resolve().parents[1]
sys.path.insert(0, str(ROOT))

hidden = (collect_submodules("netmon") + collect_submodules("uvicorn") + collect_submodules("pysnmp")
          + collect_submodules("asyncssh") + ["sqlite3"])                       # secrets.driver: sqlite3 is imported by name at run time
datas = (collect_data_files("netmon", includes=["static/**/*", "desktop/*.yaml"])
         + collect_data_files("pysnmp", include_py_files=True, includes=["smi/mibs/**/*.py"]))

a = Analysis([str(ROOT / "packaging" / "windows" / "launcher.py")], pathex=[str(ROOT)],
             hiddenimports=hidden, datas=datas,
             excludes=["tkinter", "pytest", "IPython", "matplotlib", "numpy", "PIL"])
pyz = PYZ(a.pure)
exe = EXE(pyz, a.scripts, [], exclude_binaries=True, name="NetMon", console=True,
          icon=str(ROOT / "packaging" / "windows" / "netmon.ico"),
          upx=False)
coll = COLLECT(exe, a.binaries, a.datas, name="NetMon", upx=False)
