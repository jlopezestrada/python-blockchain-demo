"""Run the blockchain demo: ``python main.py`` or ``python main.py --help``.

The program is in src/blockchain_demo. This file only finds it, so that nothing has to
be installed. It avoids modern syntax: an old Python must be able to read it in order
to say that it is too old.
"""

import sys

if sys.version_info < (3, 11):  # noqa: UP036
    sys.exit("This demo needs Python 3.11 or newer; you have %d.%d" % sys.version_info[:2])  # noqa: UP031

from pathlib import Path

# In front, so that an installed copy of the package does not hide this one.
sys.path.insert(0, str(Path(__file__).resolve().parent / "src"))

from blockchain_demo.cli import main

if __name__ == "__main__":
    sys.exit(main())
