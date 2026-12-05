"""Sends a command to the running Hindsight: shot <path> | theme <id> | page <n|settings> | show."""
import os
import sys
import time

from PySide6.QtCore import QCoreApplication
from PySide6.QtNetwork import QLocalSocket

app = QCoreApplication(sys.argv)
s = QLocalSocket()
s.connectToServer("Hindsight-" + os.environ.get("USERNAME", "user"))
if not s.waitForConnected(1000):
    sys.exit("Hindsight isn't running")
s.write(" ".join(sys.argv[1:]).encode("utf-8"))
s.flush()
s.waitForBytesWritten(1000)
time.sleep(0.2)
s.disconnectFromServer()
