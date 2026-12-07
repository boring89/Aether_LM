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

# M9: the network gateway is off unless asked for; domains are fnmatch patterns, comma-separated.
# AETHER_BODY=vm: the Operator's world is the virtual machine (python -m aether.vm.provision)
BODY = os.environ.get("AETHER_BODY", "auto")
NETWORK = os.environ.get("AETHER_NETWORK", "0").lower() in ("1", "true", "yes")
NET_ALLOW = tuple(d.strip() for d in os.environ.get("AETHER_NET_ALLOW", "*").split(",") if d.strip())
NET_DENY = tuple(d.strip() for d in os.environ.get("AETHER_NET_DENY", "").split(",") if d.strip())

CONVERSATION_DB = DATA_DIR / "conversation.db"
MEMORY_DB = DATA_DIR / "memory.db"
TASKS_DB = DATA_DIR / "tasks.db"
WORKSPACE_INDEX = DATA_DIR / "workspace_index.json"

# The only directory the FileSystem component may read.
WORKSPACE_DIR = Path(os.environ.get("AETHER_WORKSPACE", DATA_DIR / "workspace"))

# M10: perception without the LLM
MODELS_DIR = Path(os.environ.get("AETHER_MODELS_DIR", Path.home() / "models"))
WHISPER_MODEL = Path(os.environ.get("AETHER_WHISPER_MODEL", MODELS_DIR / "ggml-base.bin"))
WHISPER_CLI = os.environ.get("AETHER_WHISPER_CLI", "whisper-cli")
VISION_BIN = Path(os.environ.get("AETHER_VISION_BIN", DATA_DIR / "bin" / "aether-vision"))
