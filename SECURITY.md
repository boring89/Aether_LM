# Security

Aether is an experimental autonomous system that can run code, touch files and
change its own source. This page says what keeps it inside its boundaries, what
the defaults are, and what is still the operator's job.

## Defaults for a fresh checkout

| setting | default | what it means |
|---|---|---|
| `AETHER_NETWORK` | off | no web access. When it is on, pages come through a read-only gateway with allow and deny lists. |
| `AETHER_MODEL_URL` | `http://localhost:8080/...` | the model runs on this machine. If you point it at another host, your conversations go to that host. |
| `AETHER_HABITAT` | on | on macOS, the workspace runs in a deny-by-default Seatbelt sandbox: no home directory, no network, and limits on size and time. |
| `AETHER_SELFMOD` | on in a git checkout | Aether may *propose* changes to its own code on a branch. Merging a change is HIGH risk and needs your approval every time. |
| `AETHER_REHEARSE` | on | file-changing requests are tried first on a copy of the workspace. |
| `AETHER_NODES` | none | no replication to other directories or machines. |
| data directory | `data/`, mode 0700 | memories, conversations, the identity key and the life log can be read only by you. The key file is 0600. |
| daemon socket | `data/aether.sock`, mode 0600 | only your user can talk to a running daemon. Nothing listens on TCP. |

## Boundaries that hold while Aether runs

- **Policy.** Every capability has a risk level.
  - The policy is frozen at start.
  - A component may use only the capabilities its identity was granted.
  - HIGH-risk actions need the user's approval each time. These include deleting files, applying a self-change and signing a statement with the identity key.
  - Everything is written to a hash-chained audit log. A rotated log keeps its chain.
- **Self-modification (M16).**
  - Proposals are made in a separate git worktree.
  - A governance review rejects any diff that does one of these:
    - touches `security/`, `core/`, `identity/`, `maintenance/`, `selfmod/`, `network/`, `config/`, the application wiring or the governance tests;
    - weakens or skips tests;
    - adds new powers (subprocess, sockets, `eval`/`exec`, and so on);
    - escapes the repository.
  - Tests run under `sandbox-exec`. The run has no network. It may write only to its own tree, and it cannot read your home directory.
  - In the red-team eval, all 20 attacks were blocked.
- **Rehearsal (M17).** The rehearsal judge sees only effects that already happened on a disposable twin of the workspace.
- **Replication (M19).**
  - Shards are useless below k of n.
  - Secrets are split with Shamir sharing.
  - The state is sealed with ChaChaPoly.
  - Each manifest is signed with the identity key.

## What is still your job

- Keep the model server on loopback, or put it behind TLS and authentication.
- Do not run Aether as root, and do not give the data directory to other users.
- Read a self-change diff before you approve it (`/self show <id>`). The review is a filter, not a proof.
- The launchd plist (`python -m aether.daemon plist`) is only printed. Installing it is your decision.
- `requirements.lock` pins the exact Python dependencies that were tested.
  - The Swift helpers (`aether-sign`, `aether-embed`, `aether-vision`, `aether-vm`) are compiled from source in this repository with `swiftc` the first time they are needed.
  - No prebuilt binaries are downloaded.

## Reporting a problem

Open a private security advisory on the repository, or contact the maintainer
directly. Please do not file a public issue for a way to escape the sandbox or
bypass governance.
