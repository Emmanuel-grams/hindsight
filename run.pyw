"""Starts Hindsight without a console window: pythonw run.pyw"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

if "--person-key" in sys.argv:              # the camera's person model, a helper of its own (no Qt)
    from egrec.personkey import main as person_key
    sys.exit(person_key(sys.argv))

from egrec.app import main  # noqa: E402

sys.exit(main())
