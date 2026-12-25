"""The tests. Run them as a package, so that this puts the code of this checkout first."""

import os
import sys
from pathlib import Path

_src = str(Path(__file__).resolve().parent.parent / "src")
if _src not in sys.path:
    sys.path.insert(0, _src)

# The runtime config of whoever runs the tests must not change them: this folder does not exist.
for _name in [name for name in os.environ if name.startswith("RUNEWRIGHT_")]:
    del os.environ[_name]
os.environ["RUNEWRIGHT_CONFIG_DIR"] = str(Path(__file__).resolve().parent / "no-runtime-config")
