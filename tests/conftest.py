import sys
from pathlib import Path

# The modules of src/ import one another by bare name, as the scripts there run.
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
