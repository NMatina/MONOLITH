# MONOLITH

AI optimized to run on machines with 32 to 64 GB of VRAM, with built-in memory and a neural net.

A private AI system for one Linux computer. A local model does the thinking, a dashboard ties your offline world together, and the whole thing improves its own code while you sleep.

Nothing leaves the machine unless you ask it to: no cloud, no API bills, no account.

![checks](../../actions/workflows/ci.yml/badge.svg)

## What you get

| Part | What it does |
|---|---|
| **Brain** | A local LLM server (llama.cpp) that starts at boot. Any GGUF model; swap models with a profile file. |
| **Dashboard** | One page at `http://monolith`: AI chat first, then an offline library (Kiwix), music, artifacts, system stats, downloads, backups, logs, models. |
| **Agent tools** | The chat can search the web, read pages, run terminal commands and work with your files. |
| **Self-improvement** | At night, once the machine is idle, MONOLITH loads the most capable model you have, makes small changes to its own code, ships them, checks they work and rolls back if not. |
| **Approval gate** | Anything that touches security (sudo, keys, passwords, SSH, firewall, open ports) or money (payments, purchases, wallets) waits for you to click Approve. |
| **Voice** (optional) | "Hey MONOLITH": wake word, spoken commands and short spoken answers. |

## How it fits together

```
 browser ── http://monolith ── Caddy (this machine only)
                                  │
                         dashboard :8820 ──── chat (Open WebUI :8080) ──── agent tools :8832
                                  │                                          web, terminal, files
                     self-improvement :8831 ── approvals ◄── you click Approve / Reject
                                  │
                           brain :18080  (llama-server, model from ~/.config/monolith)
```

Every service listens on `127.0.0.1` only. Other devices on your network can't reach any of it.

## Requirements

- Ubuntu 24.04 or similar, with systemd
- [llama.cpp](https://github.com/ggml-org/llama.cpp) built with `llama-server` (CUDA build recommended)
- A GGUF model in `~/models`
- [GitHub CLI](https://cli.github.com/) (`gh`), signed in, if you want self-improvement (it works through pull requests on your copy of this repo)
- Optional: Docker for Open WebUI (chat) and Kiwix (offline library)

## Install

```sh
gh repo fork <this repo> --clone    # self-improvement works on your own copy
cd monolith
./install.sh
```

The installer asks for your password once. It is safe to run again after an update. Then:

- type `monolith` in a terminal, or open `monolith/` in your browser
- add the agent tools to Open WebUI: **Admin > Settings > Tools**, URL `http://127.0.0.1:8832`, key from `monolith agent-token`
- to let it improve itself at night: **Settings > MONOLITH > Improve every night**

## Models

The daytime model is set in `~/.config/monolith/monolith.env`. Extra models go in `~/.config/monolith/models/<name>.env`, one profile per model:

```sh
MONOLITH_MODEL="$HOME/models/qwen3.8-flash-next/UD-Q3_K_XL"   # a .gguf file, or the folder it is in
MONOLITH_RANK=90                                                # higher = more capable (default: file size)
MONOLITH_EXTRA_ARGS="-ngl 99 --n-cpu-moe 99 --mlock"            # flags for this model
```

At night MONOLITH picks the highest-ranked profile that fits in RAM + VRAM, uses it, and puts your daytime model back before morning.

### Real numbers

On one RTX 3050 (6 GB) with an i9-13900KF and 64 GB of RAM, running Qwen4 35B-A3B at Q8:

| Setting | Reading a prompt | Writing |
|---|---|---|
| Default llama.cpp flags | 7 tok/s | 14 tok/s |
| MONOLITH defaults (`config/monolith.env.example`) | **105 tok/s** | 15 tok/s |

The difference is how the prompt is read: big batches go to the GPU even though the experts live in RAM. None of the settings change the model's answers.

## Commands

| Command | What it does |
|---|---|
| `monolith` | Opens the dashboard |
| `monolith status` | Shows every service and the loaded model |
| `monolith restart` | Restarts the brain (after changing a model or setting) |
| `monolith logs [part]` | Follows a log: brain, dashboard, selfdev, agent, files, doctor |
| `monolith agent-token` | Prints the key Open WebUI needs for the agent tools |
| `monolith stop-improving` | Kill switch for self-improvement |

## How self-improvement stays safe

- One small change per cycle, on its own branch, through a pull request.
- The code that runs MONOLITH is installed root-owned in `/opt/monolith`. MONOLITH edits a separate working copy and can only go live through `/usr/local/sbin/monolith-deploy`, which it cannot change.
- Deploy health-checks the dashboard and rolls back automatically if it doesn't come up.
- Changes touching the installer, services, deploy script, agent, security code or money are held for your approval.
- `monolith stop-improving` stops everything at once.

## Known limits

- The dashboard is one large file. Splitting it into modules is the next release.
- Some dashboard features (the Models tab, voice setup) still expect Ollama from an earlier version; they are being moved to the brain.
- The approval gate is a strong rule plus pattern checks, not a sandbox. The agent runs as you, with your permissions.

## Uninstall

```sh
./uninstall.sh
```

Removes the services and `/opt/monolith`. Your data (`~/monolith`, models, music, books) stays.

## Credits

Built on [llama.cpp](https://github.com/ggml-org/llama.cpp) (MIT), [Open WebUI](https://github.com/open-webui/open-webui), [Kiwix](https://kiwix.org) (GPL-3.0), [Caddy](https://caddyserver.com) (Apache-2.0) and, for voice, [Cactus Needle](https://github.com/cactus-compute) (Apache-2.0), [Kokoro](https://github.com/thewh1teagle/kokoro-onnx) and [Piper](https://github.com/rhasspy/piper). Each is used under its own license and none is bundled in this repo.

## License

Apache 2.0
