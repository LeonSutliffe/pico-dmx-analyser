# PyInstaller spec: one portable DMXAnalyser.exe, no install needed.
# Build:  pyinstaller --noconfirm DMXAnalyser.spec
import glob
import os

block_cipher = None
EXCLUDES = [
    "tkinter", "matplotlib", "scipy", "pandas", "IPython", "PyQt5", "PyQt6", "PySide2",
    "PySide6.QtNetwork", "PySide6.QtQml", "PySide6.QtQuick", "PySide6.QtWebEngineCore",
    "PySide6.QtMultimedia", "PySide6.QtPdf", "PySide6.Qt3DCore", "PySide6.QtSql",
]

a = Analysis(
    ["run.py"],
    pathex=[os.path.abspath(".")],
    # Firmware packed in by CI (DMXAnalyser.uf2 + firmware-version.txt) for one-click update
    datas=[(f, "firmware") for f in glob.glob("dmxanalyser/firmware/*")]
          + [("dmxanalyser/icon.ico", ".")],  # window icon, loaded from _MEIPASS by app.py
    hiddenimports=["serial.tools.list_ports_windows"],
    excludes=EXCLUDES,
    noarchive=False,
)
pyz = PYZ(a.pure, a.zipped_data, cipher=block_cipher)
exe = EXE(
    pyz, a.scripts, a.binaries, a.datas, [],
    name="DMXAnalyser",
    console=False,
    upx=False,
    icon="dmxanalyser/icon.ico",  # exe icon (copy of branding/icon.ico)
)
