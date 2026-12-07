import os
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parents[3]


DATA_DIR = Path(os.environ.get("AETHER_DATA_DIR", PROJECT_ROOT / "data"))

DATA_DIR.mkdir(parents=True, exist_ok=True)


MODEL_URL = os.environ.get(
    "AETHER_MODEL_URL", "http://localhost:8080/v1/chat/completions"
)

# Reasoning ("thinking") mode multiplies reply latency (146 s vs 4 s for a short
# answer with Qwen3.5-9B on an M2 Pro), so Aether turns it off unless asked.
MODEL_THINKING = os.environ.get("AETHER_MODEL_THINKING", "0").lower() in ("1", "true", "yes")

# Run the workspace inside the sandboxed Habitat (M4). On by default where sandbox-exec exists.
HABITAT = os.environ.get("AETHER_HABITAT", "1").lower() in ("1", "true", "yes")
HABITAT_MEMORY_MB = int(os.environ.get("AETHER_HABITAT_MEMORY_MB", "512"))
HABITAT_DISK_MB = int(os.environ.get("AETHER_HABITAT_DISK_MB", "256"))

CONVERSATION_DB = DATA_DIR / "conversation.db"
MEMORY_DB = DATA_DIR / "memory.db"
TASKS_DB = DATA_DIR / "tasks.db"
WORKSPACE_INDEX = DATA_DIR / "workspace_index.json"

# The only directory the FileSystem component may read.
WORKSPACE_DIR = Path(os.environ.get("AETHER_WORKSPACE", DATA_DIR / "workspace"))
