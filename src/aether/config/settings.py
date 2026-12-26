import os
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parents[3]


DATA_DIR = Path(os.environ.get("AETHER_DATA_DIR", PROJECT_ROOT / "data"))

DATA_DIR.mkdir(parents=True, exist_ok=True, mode=0o700)
# memories, keys and the life log live here: private to this user by default
if DATA_DIR.stat().st_uid == os.getuid() and DATA_DIR.stat().st_mode & 0o077:
    DATA_DIR.chmod(0o700)


MODEL_URL = os.environ.get(
    "AETHER_MODEL_URL", "http://localhost:8080/v1/chat/completions"
)

# M20: more models to fall back on, in order, separated by spaces (e.g. a small local model, another machine).
MODEL_FALLBACK_URLS = os.environ.get("AETHER_MODEL_FALLBACK_URLS", "").split()

# M37: the model may run on another machine (the G16). Its llama-server is started with --api-key; the same
# key is kept here in a file only the user can read, and sent only to models that are not on this computer.
MODEL_KEY_FILE = Path(os.environ.get("AETHER_MODEL_KEY_FILE", str(Path.home() / ".config" / "aether" / "model_api_key")))


def model_key() -> str | None:
    """The key for a model on another machine, or None (never logged, never sent to this computer's server)."""
    try:
        key = MODEL_KEY_FILE.read_text().strip()
    except OSError:
        return None
    return key or None


def is_local_url(url: str) -> bool:
    from urllib.parse import urlsplit
    host = (urlsplit(url).hostname or "").lower()
    return host in ("localhost", "::1") or host.startswith("127.")

# Reasoning ("thinking") mode multiplies reply latency (146 s vs 4 s for a short
# answer with Qwen3.5-9B on an M2 Pro), so Aether turns it off unless asked.
MODEL_THINKING = os.environ.get("AETHER_MODEL_THINKING", "0").lower() in ("1", "true", "yes")
# The longest reply the model may write. Without a cap a reply that ran on took the full 300 s timeout and
# filled the shared 8192-token cache (12-10 17:48 and 18:14, chess). Programs and essays are under 1500.
MODEL_MAX_TOKENS = int(os.environ.get("AETHER_MODEL_MAX_TOKENS", "2048"))
# how much Aether does alone: 2 halves the gaps between readings, games, programs, quizzes, musings (12-10)
DRIVES_PACE = float(os.environ.get("AETHER_PACE", "2"))
# 12-13: by group (aether.drives.component.PACES): reading and quizzes 3, the senses 2, the VM users and musing
# 2 as before. While the model is on this computer (the G16 away), every group goes back to 1.
PACES = {"light": float(os.environ.get("AETHER_LIGHT_PACE", "3")),
         "senses": float(os.environ.get("AETHER_SENSE_PACE", "2")),
         "steady": float(os.environ.get("AETHER_PACE", "2"))}
LOCAL_PACES = {group: 1.0 for group in PACES}
# 12-13: two lanes, so Aether can play or make something in its VM, or look and listen, while it reads, writes or
# thinks (aether.drives.lanes). 1 turns it off.
DRIVES_LANES = int(os.environ.get("AETHER_LANES", "2"))
# M39 (12-13): Aether uses its VM's desktop (aether.drives.desktop). Read only by the daemon, as the lanes are, so the
# tests of everything else run without it. 0 turns it off.
DESKTOP = os.environ.get("AETHER_DESKTOP", "1").lower() in ("1", "true", "yes")
# M43 (12-19): reflex games, played by a controller she writes and runs in her VM (no model in the loop)
REFLEX = os.environ.get("AETHER_REFLEX", "1").lower() in ("1", "true", "yes")
# 12-19: her chess evaluation learned from games against herself, at sleep
CHESS_PRACTICE = os.environ.get("AETHER_CHESS_PRACTICE", "1").lower() in ("1", "true", "yes")
# M40 (12-13): general eyes for the desktop (aether.perception.eyes): elements, change after each action, a visual
# vocabulary she builds. Read only by the daemon, as DESKTOP is; 0 leaves M39's OCR lines alone. Her sight names at
# most EYES_NAMES_PER_DAY unknown icons a day (one small picture each).
EYES = os.environ.get("AETHER_EYES", "1").strip().lower() in ("1", "true", "yes")  # 12-13: as every other flag
EYES_NAMES_PER_DAY = int(os.environ.get("AETHER_EYES_NAMES_PER_DAY", "12"))
# Claude visits (12-10): on only when an API key is there (aether.visitor.load_key); AETHER_VISITOR=0 turns it off
VISITOR = os.environ.get("AETHER_VISITOR", "1").lower() in ("1", "true", "yes")
VISITOR_MODEL = os.environ.get("AETHER_VISITOR_MODEL", "claude-sonnet-5-5")  # the user's choice (12-10)
VISITOR_PER_DAY = int(os.environ.get("AETHER_VISITOR_PER_DAY", "2"))
VISITOR_TURNS = int(os.environ.get("AETHER_VISITOR_TURNS", "12"))  # longer talks, as the user asked
VISITOR_DAILY_USD = float(os.environ.get("AETHER_VISITOR_DAILY_USD", "1.0"))
# 12-26 the user: no cap in all (a visit costs about $0.2 on their monthly plan); the daily cap stays as a runaway guard.
# Set AETHER_VISITOR_TOTAL_USD to a number to put one back.
VISITOR_TOTAL_USD = float(os.environ["AETHER_VISITOR_TOTAL_USD"]) if os.environ.get("AETHER_VISITOR_TOTAL_USD") else None
# How many tokens one prompt may fill, reply included (12-13). The servers (G16 and the Mac stand-in) run
# -c 32768 with an 8-bit cache: the model is a hybrid, only 8 of its 32 layers attend, so that costs ~0.6 GB.
# The 4 slots share one cache, so a prompt gets 24576 and 8192 stays for whatever else runs at that moment.
# It was 8192 from 12-09 for the Mac's memory; trimming then cost Aether its own recent words (12-10 22:53).
MODEL_CONTEXT = int(os.environ.get("AETHER_MODEL_CONTEXT", "24576"))

# Run the workspace inside the sandboxed Habitat (M4). On by default where sandbox-exec exists.
HABITAT = os.environ.get("AETHER_HABITAT", "1").lower() in ("1", "true", "yes")
HABITAT_MEMORY_MB = int(os.environ.get("AETHER_HABITAT_MEMORY_MB", "512"))
HABITAT_DISK_MB = int(os.environ.get("AETHER_HABITAT_DISK_MB", "256"))

# M9: the network gateway is off unless asked for; domains are fnmatch patterns, comma-separated.
# AETHER_BODY=vm: the Operator's world is the virtual machine (python -m aether.vm.provision)
BODY = os.environ.get("AETHER_BODY", "auto")
# M29: the daemon keeps the VM (when provisioned) as a workshop where Aether runs its own programs
WORKSHOP = os.environ.get("AETHER_WORKSHOP", "1").lower() in ("1", "true", "yes")
# 12-13: where the workshop VM runs (docs/vm-g16-plan.md). "local": this Mac, as before. "aethervm@<G16>": under
# QEMU on the G16, by ssh with a key that may only run aether-vmctl there, and a host key pinned in its own file.
# The Mac's VM stands in while the G16 is away, unless AETHER_VM_FALLBACK=none (then the workshop waits).
VM_HOST = os.environ.get("AETHER_VM_HOST", "local").strip() or "local"
VM_KEY = Path(os.environ.get("AETHER_VM_KEY", str(Path.home() / ".ssh" / "aether-vm"))).expanduser()
VM_KNOWN_HOSTS = Path(os.environ.get("AETHER_VM_KNOWN_HOSTS",
                                     str(Path.home() / ".ssh" / "aether-vm.known_hosts"))).expanduser()
VM_FALLBACK = os.environ.get("AETHER_VM_FALLBACK", "local").strip().lower() or "local"
# M42 (docs/m42.md): a second VM on the G16 whose only way out is the filtering proxy there (Online.*). Off unless
# AETHER_VM_NET=1, and only with AETHER_VM_HOST naming the G16; never on this Mac (its VM has no proxy).
VM_NET = os.environ.get("AETHER_VM_NET", "0").strip().lower() in ("1", "true", "yes")
# M55 (docs/m55.md): the six real-time games in the workshop's desktop, off until the G16's golden image has them
# and the arcade agent (AETHER_ARCADE=1)
VM_ARCADE = os.environ.get("AETHER_ARCADE", "0").strip().lower() in ("1", "true", "yes")
VM_NET_RUNS_DAILY = int(os.environ.get("AETHER_VM_NET_RUNS_DAILY", "60"))
# M30: step aside (hold the drives, stop the model server) while something else keeps the GPU busy
YIELD = os.environ.get("AETHER_YIELD", "1").lower() in ("1", "true", "yes")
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
EYES_BIN = Path(os.environ.get("AETHER_EYES_BIN", DATA_DIR / "bin" / "aether-eyes"))  # M40
# M28: pictures, drawing and the garden. Built, but off until the user turns it on (AETHER_SIGHT=1).
SIGHT = os.environ.get("AETHER_SIGHT", "0").lower() in ("1", "true", "yes")
IMAGES_DIR = Path(os.environ.get("AETHER_IMAGES_DIR", DATA_DIR / "images"))
# M31: the knowledge map (concepts and links of what Aether met, sorted in its sleep). On by the user's word.
KNOWLEDGE = os.environ.get("AETHER_KNOWLEDGE", "1").lower() in ("1", "true", "yes")
# M43 S1: Guard holds the daily exam's key and marks (on unless AETHER_GUARD=0)
GUARD = os.environ.get("AETHER_GUARD", "1").lower() in ("1", "true", "yes")
# M31: hearing (a sound library, Apple's SoundAnalysis) and composing tunes. Off until the library is in.
# M32: web reading from a short allowlist (Wikipedia, Wikibooks); off unless AETHER_WEB=1
WEB = os.environ.get("AETHER_WEB", "0").lower() in ("1", "true", "yes")
# M33: the real weather of one place (Open-Meteo) for the garden; Taipei unless set
WEATHER_PLACE = os.environ.get("AETHER_WEATHER_PLACE", "Taipei")
WEATHER_LAT = float(os.environ.get("AETHER_WEATHER_LAT", "25.03"))
WEATHER_LON = float(os.environ.get("AETHER_WEATHER_LON", "121.57"))
WEB_DAILY = int(os.environ.get("AETHER_WEB_DAILY", "60"))  # M34: 60, with five more sources
# M35: watching videos (the library is filled by scripts/fetch_videos.py) and lab experiments as films
VIDEO = os.environ.get("AETHER_VIDEO", "0").lower() in ("1", "true", "yes")
VIDEOS_DIR = Path(os.environ.get("AETHER_VIDEOS_DIR", DATA_DIR / "videos"))
HEARING = os.environ.get("AETHER_HEARING", "0").lower() in ("1", "true", "yes")
SOUNDS_DIR = Path(os.environ.get("AETHER_SOUNDS_DIR", DATA_DIR / "sounds"))
HEARING_BIN = Path(os.environ.get("AETHER_HEARING_BIN", DATA_DIR / "bin" / "aether-hearing"))
# M31: the physics lab (a simulated world; the model only chooses settings). On by the user's word.
LAB = os.environ.get("AETHER_LAB", "1").lower() in ("1", "true", "yes")
# 12-09: a toolbox of Aether's own modules, kept across the workshop's fresh boots, each with its own tests.
# Built, off until the user's agreed date (AETHER_CRAFT=1).
CRAFT = os.environ.get("AETHER_CRAFT", "0").lower() in ("1", "true", "yes")

# Self-modification (M16): Aether may propose changes to its own code (applying one always asks the user).
SELFMOD = os.environ.get("AETHER_SELFMOD", "1").lower() in ("1", "true", "yes") and (PROJECT_ROOT / ".git").exists()

# Cognitive simulation (M17): rehearse file-changing requests on a twin of the workspace first.
REHEARSE = os.environ.get("AETHER_REHEARSE", "1").lower() in ("1", "true", "yes")

# Distributed Aether (M19): directories on other devices that each hold one sealed piece of Aether.
NODES = [Path(p).expanduser() for p in os.environ.get("AETHER_NODES", "").split(os.pathsep) if p.strip()]
NODES_K = int(os.environ.get("AETHER_NODES_K", "0")) or max(1, (len(NODES) + 1) // 2)

# 12-18: Library search by meaning as well as words, through the G16's CPU (library/hybrid.py and the SSH tunnel,
# com.aether.retrieval-tunnel); falls back to FTS alone when the G16 is away. 0 turns it off.
LIBRARY_HYBRID = os.environ.get("AETHER_LIBRARY_HYBRID", "1").lower() in ("1", "true", "yes")
# M43 S7: her walking practice on a headless copy of her body, at sleep (only with the world on)
WALK_PRACTICE = os.environ.get("AETHER_WALK_PRACTICE", "1").lower() in ("1", "true", "yes")
