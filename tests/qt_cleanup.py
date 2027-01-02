"""Teardown for isolated Qt scenarios that drive events without app.exec()."""
from PyQt6 import sip
from PyQt6.QtCore import QCoreApplication, QEvent, QThread


def destroy_window(window):
    # processEvents() alone does not drain DeferredDelete. Do not leave the
    # Qt tree (including pending detached widgets) for SIP's shutdown sweep.
    assert window.thread() == QThread.currentThread()
    window.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    assert sip.isdeleted(window)
