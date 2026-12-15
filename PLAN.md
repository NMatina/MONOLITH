# MONOLITH plan (living document, updated as we go)

Last update: 2026-12-10, 21:45 Pacific (MONOLITH 4.1)

## Rules
- Download nothing below **8-bit**. Run nothing below **6-bit**. (Enforced by MONOLITH 3.2+, `~/.config/monolith/model-rules.json`.)
- Keep nothing inferior to what sits in a slot.
- No 3.x Qwen models.

## Machine
| Part | Now | After V100 day |
|---|---|---|
| GPUs | RTX 3050 6 GB | 2x Tesla V100S 32 GB + RTX 3050 = 70 GB VRAM |
| RAM | 64 GB DDR4 | same |
| Fast disk (NVMe) | 938 GB, ~387 GB free on Dec 10 | |
| SLOW STORAGE (sdb2) | 916 GB, 272 GB free (books 284, music 45, models 269) | |

## Slots (Models tab)
| Slot | Model | Status |
|---|---|---|
| LOW | empty | wait for a real 4.x small model |
| MEDIUM | empty | candidate: Inkling 2 Mini Q8 (downloading) |
| **HIGH (default)** | Qwen4-35B-A3B UD-Q8_K_XL, 62 GB | **LOADED** with 64K context (fixed in 3.8: MTP and pinned GPU layers made it fail on the 3050) |
| ULTRA | empty | best 4.x coding model when one exists |
| UNCENSORED | Qwen4-35B-A3B UD-Q8_K_XL + Spellbreaker v2 LoRA (51 MB, ~/models/loras) | added 8.0; replaces the AtomicChat uncensored copy (deleted) |
| APOCALYPSE | empty | GLM-5.3-Flash Q8 when complete (never the default) |

## Downloads
| Model | 8-bit size | Where | State |
|---|---|---|---|
| Inkling 2 Mini UD-Q8_K_XL | 23.5 GB | ~/models | **done** 2026-12-11 (with vision file); not in a slot, Nick picks |
| Gemma 4 31B UD-Q8_K_XL | 36 GB | ~/models | **done** 2026-12-11 (with vision file); not in a slot, Nick picks |
| GLM-5.3-Flash Q8_0 | 341 GB | SLOW | downloading (hf download from the Terminal tab; 269 GB on disk at 16:07Z incl. stale partial files to clean after) |
| MiniMax H3 FL2VA (BF16) + H3 Turbo LoRAs (lightx2v, v1.3 4-step + 8-step, BF16) | ~147 GB | ~/models/minimax-h3 | downloading since 2026-12-11 17:00Z (hf download from the Terminal tab, log ~/monolith/state/models/minimax-h3.log). Video + stereo audio generator (33B), not a chat model: no slot. Runs in ComfyUI / Diffusers / LightX2V, needs the V100s |
| Z-Image-Turbo (Comfy-Org, BF16 + Qwen3-4B encoder + VAE) | 20.7 GB | ~/models/comfyui | downloading since 2026-12-12 01:30Z (picture model for ComfyUI, Apache-2.0) |
| Inkling 2 Small UD-Q8_K_XL | 484 GB | | **does not fit any disk**: needs a new drive |
| Nemotron 3.5 Super Q8_0 | 132 GB | | after GLM, if space allows |
| Ling 3.2 air Q8_0 | 136 GB | | after GLM, if space allows |
| MiniMax M3.1 Flash UD-Q8_K_XL | 259 GB | | needs a new drive |
| DeepSeek V4.1 Flash UD-Q8_K_XL | 508 GB | | needs a new drive |

Space: NVMe ~387 GB free minus ~115 GB still coming = ~270 GB left. SLOW 272 GB free, GLM needs ~150 GB more (plus stale partial files to clean after it finishes). The archive list needs **a 4 to 8 TB drive**.

## V100 day checklist
1. Timeshift snapshot.
2. Install the cards, the QuixiAI driver, then lock it (`sudo apt-mark hold` on the driver packages). `nvidia-smi` shows 3 cards.
3. **`monolith engine build`** (Terminal tab): rebuilds llama.cpp for compute 7.0 + 8.6 with a CUDA 12 toolkit (CUDA 13 cannot build for V100). Until then the brain cannot use the V100s.
4. Remove the 16K floor line added on Dec 10 (`sed -i '/MONOLITH_CTX_MIN/d' ~/.config/monolith/monolith.env`), then `monolith models preset` and `monolith restart`.
5. Check the Models tab: HIGH should say "all on GPU".
6. Benchmarks to run: llama.cpp vs Strata (a Reddit user reports Qwen4 Q8 at ~180 tok/s on Strata with V100 16+32 GB); experts k=8 vs k=16 (`override-kv qwen4exp.expert_used_count=int:16`); `MONOLITH_ENGRAM_CPU=1` (n-gram table in RAM, more VRAM for context).
7. Switch on Hermes (Harness tab, ADD-ONS), then `hermes pm install chromium` for its browser tools.

## Memory (the "brain" database)
- Supabase on 127.0.0.1:8000 holds the memories (facts, neurons, synapses with weights). Reached by every harness through **monolith-memory** on 127.0.0.1:8834: `/search`, `/recall` (spreads along synapses), `/neuron`, `/overview`, `/boot`, `/recent`; `POST /remember /forget /fact /neuron /link /reinforce /cofire` (4.5).
- Skill `monolith-memory` installed in ~/.dsh/skills and ~/.agents/skills; Hermes gets it at the first update after Hermes is switched on.
- The key lives in ~/.config/monolith/memory.json (copied from Open WebUI's monolith_brain tool), so memory works whatever the chat app is.

## Harnesses
- Open WebUI, DeepSeek Harness (DSH), Hermes (add-on, needs 64K context), MONOLITH agent.
- Web search: SearXNG add-on on 127.0.0.1:8888.

## Studio (5.4+)
- ComfyUI installed and running (127.0.0.1:8188, Studio tab), Blender installed (snap). Agents: draw_image, picture_models, blender_run.
- FLUX 3 Image Klein (best fit for V100s, commercial OK under $5M) needs Nick to accept BFL terms on Hugging Face first.

## MONOLITH Hands (4.5): same hands and brain for every harness and model
- One tool set (agent on 8832): terminal, every file, real browser (8835), web search, neural net (recall with synapse spreading, write, link, reinforce, cofire), dashboard tabs/music/visualizers/themes, offline library.
- Doors: MCP (`monolith-agent.py mcp`) in DSH's profile and Hermes' config; Open WebUI tool "MONOLITH Hands" on every MONOLITH model; OpenAPI; `monolith-hands call` from any shell; skill monolith-hands + global AGENTS.md.
- Permissions: Harness tab > HANDS (allowed / ask me / off per area, command allow-list, approvals with "always allow"). Defaults: see and search everything; write, edit, move, delete and non-basic commands ask; browser allowed; passwords never typed.
- Swarm (4.9): named workers in parallel on the brain with Hands + neural net, then @verifier; roles in swarm/agents and ~/.agents/agents; Harness > Swarm. Faster with the V100s (more parallel slots).

## Watching (not yet)
- **Ciru Qwen4-35B MASTERCLASS 6.0** (ciruai): fast on AMD Strix Halo through its own Loom engine. Today's build is below 8-bit with heavy speculative decoding; a Q8 edition is promised. Check again when the Q8 is out and whether Loom runs on NVIDIA/V100.
- **Strata**: now runs Qwen4; one user reports Qwen4 Q8 at ~180 tok/s on V100 16+32 GB. Benchmark on V100 day.
- **Inkling 2 Small** (594B): needs a bigger drive.

## Ideas parked
- Download queue (one at a time, full speed each).
- Per-slot "16 experts" switch if the V100 test wins.
- Eq. 4 router fix (only an SGLang patch exists).
