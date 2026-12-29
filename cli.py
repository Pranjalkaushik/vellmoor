"""`vellmoor` command (pipx). The game's modules import each other by bare name, so put their folder on sys.path first."""
import sys
from pathlib import Path


def main():
    sys.path.insert(0, str(Path(__file__).parent))
    import vellmoor
    try:
        vellmoor.main()
    except (KeyboardInterrupt, EOFError):
        print("\nBye.")
