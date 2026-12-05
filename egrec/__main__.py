import sys

if "--person-key" in sys.argv:              # the camera's person model, a helper of its own (no Qt)
    from .personkey import main as person_key
    sys.exit(person_key(sys.argv))

from .app import main  # noqa: E402

sys.exit(main())
