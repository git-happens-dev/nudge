# PyInstaller spec: builds Nudge.exe (no console, for the Start menu / login)
# and the CLI as nudge-cli.exe (console), sharing one folder.
# Run from the repo root:  pyinstaller packaging/windows/nudge.spec
import os

root = os.path.abspath(os.path.join(SPECPATH, "..", ".."))
icons = os.path.join(root, "nudge", "resources", "icons")
ico = os.path.join(SPECPATH, "nudge.ico")

a = Analysis(
    [os.path.join(root, "nudge", "__main__.py")],
    pathex=[root],
    datas=[(icons, "nudge/resources/icons")],
    excludes=["dbus_next", "Xlib", "tkinter"],
)
pyz = PYZ(a.pure)

gui = EXE(pyz, a.scripts, [], exclude_binaries=True, name="Nudge", console=False,
          icon=ico if os.path.exists(ico) else None)
cli = EXE(pyz, a.scripts, [], exclude_binaries=True, name="nudge-cli", console=True,
          icon=ico if os.path.exists(ico) else None)
coll = COLLECT(gui, cli, a.binaries, a.datas, name="Nudge")
