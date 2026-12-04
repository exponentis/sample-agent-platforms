"""Where the server's code is in this layout (the sketch's src/, split): common/, each framework's adapter, and its
sample agent's folder; what a test's own process is given as its PYTHONPATH, beside tests/. Each framework's modules
are named apart (strands_invoker, openhands_invoker; strands_agent, openhands_agent), so one path serves both: an
environment has one framework installed, and imports its own."""
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]  # agent-server/
CODE = [ROOT / "common", ROOT / "adapters" / "strands", ROOT / "adapters" / "openhands",
        ROOT.parent / "agents" / "strands-shop", ROOT.parent / "agents" / "openhands-shop"]
