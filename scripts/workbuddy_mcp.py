"""Absolute-path entry point for WorkBuddy, independent of its working directory."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from opsagent.mcp import main


if __name__ == "__main__":
    main()
