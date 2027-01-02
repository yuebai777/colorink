"""PyInstaller normally imports QtCore (to embed qt.conf) before main.py."""
from core import startup_gate

startup_gate.start()
