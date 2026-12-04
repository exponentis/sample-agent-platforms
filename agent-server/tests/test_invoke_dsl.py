"""The invoke DSL itself, whatever framework is installed: what it needs."""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

SRC = Path(__file__).parents[1] / "common"


def test_the_invoke_dsl_needs_only_pythons_own_library():
    dsl = ["invoke_dsl", "run_types", "traces", "runner_helpers", "invocations"]  # common/: no framework's invoker
    said = subprocess.run([sys.executable, "-c", f"import sys; before = set(sys.modules); import {', '.join(dsl)}; "
                           "print(sorted({name.split('.')[0] for name in set(sys.modules) - before} "
                           f"- set(sys.stdlib_module_names) - set({dsl!r})))"],
                          capture_output=True, text=True, check=True, env={"PYTHONPATH": str(SRC)})
    assert said.stdout.strip() == "[]"
