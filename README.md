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
| **Harness** | [DeepSeek Harness](https://github.com/deepseek-ai/deepseek-harness) (DSH), a coding agent with its own web UI, wired to the brain. 12 community plugins, all on by default, each switchable in the Harness tab. |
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
                                  │
                           harness :3080 (DSH coding agent + plugins)
```

Every service listens on `127.0.0.1` only, with one exception you control: the DSH-pocket plugin lets your phone reach DSH over your Wi-Fi, behind a PIN. Switch it off in the Harness tab if you don't want that. Its internet tunnel stays off unless you turn it on in DSH.

## Requirements

- Ubuntu 24.04 (or similar, with systemd)
- An NVIDIA card is strongly recommended (works from 6 GB with 32 GB+ RAM; best with the whole model in VRAM). Without one it runs on the CPU, slowly.
- Disk space for the model: 28 to 63 GB, depending on what fits your machine
- Optional: [GitHub CLI](https://cli.github.com/) (`gh`), signed in, for self-improvement (it works through pull requests on your own copy)
- Optional: Docker, for Open WebUI (a second chat app) and Kiwix (offline library)

Everything else (the brain engine, the model, Node.js, the coding harness and its plugins) the installer gets for you.

## Install

```sh
git clone https://github.com/NMatina/MONOLITH.git ~/monolith-src
cd ~/monolith-src
./install.sh
```

Want self-improvement? Fork it instead: `gh repo fork NMatina/MONOLITH --clone`, then `./install.sh` in that folder.

What the installer does on a fresh machine:

1. **Builds the brain engine**: [llama.cpp](https://github.com/ggml-org/llama.cpp), for your NVIDIA card (or CPU only). About 10 to 20 minutes, once.
2. **Picks the model that fits**: the biggest Qwen4-35B-A3B your graphics card plus RAM can hold, from Q8 (62 GB) down to Q2 (28 GB), and downloads it with its vision file. If the download stops, run `./install.sh` again and it resumes.
3. **Tunes the speed settings** for your machine: everything on the GPU when it fits (with a 128K context), otherwise core layers on the GPU and the experts in RAM.
4. **Installs the dashboard, the coding harness (DSH + 12 plugins), the agent tools, nightly self-improvement and nightly updates**, all as services that start at boot.
5. Sets up **http://monolith** in your browser.

It asks for your password once. Safe to run again any time. Then:

- type `monolith` in a terminal, or open `monolith/` in your browser
- the 🤖 MONOLITH tab is your chat; pick DeepSeek Harness or Open WebUI in the **Harness** tab
- updates: click the version badge (MONOLITH also updates itself every night)
- to let it improve itself at night: **Settings > MONOLITH > Improve every night**

Already have llama.cpp or a model? Put their paths in `~/.config/monolith/monolith.env` before installing, or use `./install.sh --no-model`.

## Models

The **Models** tab has four brain slots: **LOW, MEDIUM, HIGH, ULTRA**. Drag an installed model onto a slot. The strongest filled slot is the default (`qwen4`), which the agent and the night run use.

With any slot filled, the brain runs llama.cpp's router mode: one server on port 18080 that loads each slot's model when it is asked for, and unloads the least used one when memory runs short. Every chat app sees the slots:

| App | What it shows |
|---|---|
| DeepSeek Harness | provider **MONOLITH** with one model per slot |
| Open WebUI, any OpenAI app | `monolith-low`, `monolith-medium`, `monolith-high`, `monolith-ultra` |
| Agent, night run | `qwen4`, the strongest slot |

The tab also lists every model on disk (`~/models`, `<drive>/monolith/models` on extra drives, and folders in `MONOLITH_MODELS_DIRS`), shows downloads with Pause and Resume, and has a **Library** that searches Hugging Face and marks which sizes fit your graphics cards. From a terminal: `monolith models`, `monolith-models assign ultra <file>`, `monolith-models download <repo> <size>`.

With no slots filled, the brain runs one model from `~/.config/monolith/monolith.env`, and the old night profiles still work: extra models go in `~/.config/monolith/models/<name>.env`:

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
| `monolith harness` | Opens DSH. Also `monolith harness list`, `on`, `off`, `plugin <id|all> on|off` |
| `sudo monolith-update check` / `apply` | Check for a new version / update now (also in the dashboard: click the version badge) |
| `monolith agent-token` | Prints the key Open WebUI needs for the agent tools |
| `monolith stop-improving` | Kill switch for self-improvement |

## Harness plugins

Installed and on by default, each pinned to an exact version that was read before it was added (`harness/plugins.json`):

DSH-ops, Qwen local QoL (connects DSH to the brain), Auto-continue, DSH-pocket (phone), Planning with files, Free search, Rewind, Claude style, Better sidebar, Prompt rewriter, Skills manager, Archive manager.

Switch them in the **Harness** tab or with `monolith harness plugin <id> on|off`. DSH restarts by itself.

**Add extensions** (Harness tab) browses every public DSH plugin directory at once ([dshworks](https://github.com/dshworks/awesome-dsh-plugins), [dsh-suite](https://github.com/whyihaveyou/dsh-suite), [dsh-plugin-shop](https://github.com/LivXue/dsh-plugin-shop)), checks each plugin's declared DSH range against the DSH you run, and shows only the ones that fit unless you ask for more. Each card shows stars, last update, risk flags and screenshots from its README; the Installed list shows what each plugin costs in tokens per message, measured on your machine. Also `monolith-harness add <name>` / `remove <name>`. DSH's own telemetry is switched off. `./install.sh --no-harness` skips all of it.

## How self-improvement stays safe

- One small change per cycle, on its own branch, through a pull request.
- The code that runs MONOLITH is installed root-owned in `/opt/monolith`. MONOLITH edits a separate working copy and can only go live through `/usr/local/sbin/monolith-deploy`, which it cannot change.
- Deploy health-checks the dashboard and rolls back automatically if it doesn't come up.
- Changes touching the installer, services, deploy script, agent, security code or money are held for your approval.
- `monolith stop-improving` stops everything at once.

## Known limits

- The dashboard is one large file. Splitting it into modules is the next release.
- Voice setup still expects Ollama from an earlier version; it is being moved to the brain.
- The approval gate is a strong rule plus pattern checks, not a sandbox. The agent runs as you, with your permissions.

## Uninstall

```sh
./uninstall.sh
```

Removes the services and `/opt/monolith`. Your data (`~/monolith`, models, music, books) stays.

To wipe an install completely (including an old Ornith setup) and start clean: `./purge.sh`, then `./install.sh`.

## Credits

Built on [llama.cpp](https://github.com/ggml-org/llama.cpp) (MIT), [Open WebUI](https://github.com/open-webui/open-webui), [Kiwix](https://kiwix.org) (GPL-3.0), [Caddy](https://caddyserver.com) (Apache-2.0) and, for voice, [Cactus Needle](https://github.com/cactus-compute) (Apache-2.0), [Kokoro](https://github.com/thewh1teagle/kokoro-onnx) and [Piper](https://github.com/rhasspy/piper). Each is used under its own license and none is bundled in this repo.

## License

Apache 2.0
