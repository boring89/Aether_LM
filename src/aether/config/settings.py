import os
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parents[3]


DATA_DIR = Path(os.environ.get("AETHER_DATA_DIR", PROJECT_ROOT / "data"))

DATA_DIR.mkdir(parents=True, exist_ok=True)


MODEL_URL = os.environ.get(
    "AETHER_MODEL_URL", "http://localhost:8080/v1/chat/completions"
)

CONVERSATION_DB = DATA_DIR / "conversation.db"

# The only directory the FileSystem component may read.
WORKSPACE_DIR = Path(os.environ.get("AETHER_WORKSPACE", DATA_DIR / "workspace"))
