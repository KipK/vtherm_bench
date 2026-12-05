"""Import isolation check: an arm must import its own tree and the pinned dependencies, nothing else.

The check runs in a fresh interpreter in isolated mode (no ``PYTHONPATH``, no user site, no current directory), with
only the arm tree and the dependency roots added to ``sys.path``. Every loaded module of the arm package must come from
the arm tree, every module of a dependency package from its snapshot.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

CHECK_SCRIPT = r"""
import importlib, json, os, sys
spec = json.loads(sys.argv[1])
sys.path[:0] = spec["sys_path"]
errors = []
for name in spec["modules"]:
    try:
        importlib.import_module(name)
    except Exception as err:  # report every failure, not only the first
        errors.append(f"import {name}: {type(err).__name__}: {err}")
owners = spec["owners"]  # package prefix -> root it must come from
checked = {prefix: 0 for prefix in owners}
for mod_name, module in list(sys.modules.items()):
    for prefix, root in owners.items():
        if mod_name == prefix or mod_name.startswith(prefix + "."):
            files = [getattr(module, "__file__", None)] + list(getattr(module, "__path__", []) or [])
            files = [f for f in files if f]
            if not files:
                continue
            checked[prefix] += 1
            outside = [f for f in files if not os.path.realpath(f).startswith(root + "/")]
            if outside:
                errors.append(f"{mod_name} loaded from {outside[0]} (expected under {root})")
for prefix, count in checked.items():
    if count == 0:
        errors.append(f"no module of {prefix} was loaded")
print(json.dumps({"errors": errors, "checked": checked}))
"""


def check_imports(python: Path, sys_path: list[Path], modules: tuple[str, ...],
                  owners: dict[str, Path], timeout_s: float = 300.0) -> dict:
    """Run the check in ``python``; returns {"errors": [...], "checked": {prefix: module count}}."""
    spec = {
        "sys_path": [str(p.resolve()) for p in sys_path],
        "modules": list(modules),
        "owners": {prefix: str(root.resolve()) for prefix, root in owners.items()},
    }
    result = subprocess.run([str(python), "-I", "-c", CHECK_SCRIPT, json.dumps(spec)],
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=timeout_s, check=False)
    lines = result.stdout.decode().strip().splitlines()
    if result.returncode != 0 or not lines:
        return {"errors": [f"check interpreter failed: {result.stderr.decode().strip()[-2000:]}"], "checked": {}}
    return json.loads(lines[-1])


def current_python() -> Path:
    return Path(sys.executable)
