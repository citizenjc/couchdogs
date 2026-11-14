import sys
from pathlib import Path

STACK = Path(__file__).resolve().parent.parent
REPO = STACK.parent
sys.path.insert(0, str(STACK / "wolf-config"))
sys.path.insert(0, str(STACK / "runner"))
sys.path.insert(0, str(STACK / "padd"))
