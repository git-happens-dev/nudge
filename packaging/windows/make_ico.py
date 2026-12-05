"""Render the SVG app icon to packaging/windows/nudge.ico (uses Qt's ICO writer)."""
import os
import sys

from PySide6.QtGui import QGuiApplication, QIcon

here = os.path.dirname(os.path.abspath(__file__))
app = QGuiApplication(sys.argv)
icon = QIcon(os.path.join(here, "..", "..", "nudge", "resources", "icons", "nudge.svg"))
if not icon.pixmap(256, 256).toImage().save(os.path.join(here, "nudge.ico")):
    sys.exit("could not write nudge.ico")
print("wrote nudge.ico")
