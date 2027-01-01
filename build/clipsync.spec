# Сборка ClipSync в приложение: pyinstaller build/clipsync.spec
# На Mac получается dist/ClipSync.app, на Windows — dist/ClipSync/ClipSync.exe
import sys
from pathlib import Path

ROOT = Path(SPECPATH).parent
MAC = sys.platform == "darwin"
WIN = sys.platform.startswith("win")
VERSION = "1.8.1"

hidden = [
    "pystray._darwin" if MAC else "pystray._win32",
    "pynput.keyboard._darwin" if MAC else "pynput.keyboard._win32",
    "pynput.mouse._darwin" if MAC else "pynput.mouse._win32",
    "PIL.ImageTk",
    "ifaddr",
    "send2trash",
]
if WIN:
    from comtypes.client import GetModule
    uia = GetModule("UIAutomationCore.dll")
    hidden += [uia.__name__, uia.__wrapper_module__.__name__]
    hidden += ["win32com.client", "win32clipboard", "win32con", "webview.platforms.winforms", "webview.platforms.edgechromium"]
if MAC:
    hidden += ["webview.platforms.cocoa", "Quartz", "AppKit", "Foundation", "PyObjCTools.AppHelper"]

a = Analysis(
    [str(ROOT / "clipsync.py")],
    pathex=[str(ROOT)],
    datas=[(str(ROOT / "ui.html"), ".")] + [(str(p), ".") for p in ROOT.glob("layout_*.wav")],
    hiddenimports=hidden,
    excludes=["tkinter", "matplotlib", "numpy"],
    noarchive=False,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="ClipSync",
    console=False,
    icon=str(ROOT / "build" / ("icon.icns" if MAC else "icon.ico")),
    target_arch=None,
)
coll = COLLECT(exe, a.binaries, a.datas, name="ClipSync")

if MAC:
    app = BUNDLE(
        coll,
        name="ClipSync.app",
        icon=str(ROOT / "build" / "icon.icns"),
        bundle_identifier="ru.kamuihq.clipsync",
        version=VERSION,
        info_plist={
            "CFBundleName": "ClipSync",
            "CFBundleDisplayName": "ClipSync",
            "CFBundleShortVersionString": VERSION,
            "CFBundleVersion": VERSION,
            "LSUIElement": True,            # без значка в Dock — только в строке меню
            "LSMinimumSystemVersion": "12.0",
            "NSHighResolutionCapable": True,
            "NSLocalNetworkUsageDescription":
                "ClipSync передаёт скопированное на твой второй компьютер в этой Wi-Fi сети.",
            "NSAppleEventsUsageDescription":
                "ClipSync вставляет выбранную запись в программу, где ты печатаешь.",
        },
    )
