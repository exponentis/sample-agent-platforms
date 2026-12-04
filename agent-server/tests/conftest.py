"""The folder's .env, where there is one, into the environment (what's set already kept): the live tests' key. And
each framework's test files collected only where the framework is installed: an environment (an image, a venv) has
one framework's requirements (requirements/<framework>.txt)."""
from importlib.util import find_spec
from pathlib import Path

from dotenv import load_dotenv

load_dotenv(Path(__file__).parents[1] / ".env", override=False)

FRAMEWORKS = {"strands": "strands", "openhands": "openhands.sdk"}  # each, by the package it's imported as


def _installed(package: str) -> bool:
    try:
        return find_spec(package) is not None
    except ModuleNotFoundError:  # its parent package isn't there
        return False


collect_ignore_glob = [f"test_{name}_*.py" for name, package in FRAMEWORKS.items() if not _installed(package)]
