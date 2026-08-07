from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parents[3]


DATA_DIR = PROJECT_ROOT / "data"

if not DATA_DIR.exists():
    DATA_DIR.mkdir()


MODEL_URL = "http://localhost:8080/v1/chat/completions"

MEMORY_DB = DATA_DIR / "memory.db"