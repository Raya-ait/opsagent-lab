"""Run both services with the current Python; no pip install required."""
import os
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def main():
    # Loading .env locally keeps the local and Compose configuration consistent.
    env = os.environ.copy()
    dot_env = ROOT / ".env"
    if dot_env.exists():
        for line in dot_env.read_text(encoding="utf-8-sig").splitlines():
            if line.strip() and not line.lstrip().startswith("#") and "=" in line:
                key, value = line.split("=", 1)
                env.setdefault(key.strip(), value.strip().strip('"').strip("'"))
    children = []
    try:
        for module in ("opsagent.demo", "opsagent.server"):
            children.append(subprocess.Popen([sys.executable, "-m", module], cwd=ROOT, env=env))
        print("Open http://127.0.0.1:8000 ; Ctrl+C stops both services.", flush=True)
        while all(child.poll() is None for child in children):
            time.sleep(0.5)
        raise SystemExit("A service exited; check whether ports 8000/8001 are occupied.")
    except KeyboardInterrupt:
        pass
    finally:
        for child in children:
            if child.poll() is None:
                child.terminate()
        for child in children:
            try:
                child.wait(timeout=5)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait()


if __name__ == "__main__":
    main()

