# Changelog

## 8.9 (2026-12-20)

- 📊 Dashboard is the main panel again: ⌘ Command moves to the end of the tab row and no longer opens first. Nothing was removed.
- The Gauges column gets variety instead of seven identical rev counters. Every gauge is kept, only its instrument changes: SWAP % is now an LED-row meter, GPU °C a thermometer, GPU WATTS an LED staircase, VRAM % a ticked ring.
- New IRIS CORE (on GPU FAN, double width): the outer scale ring lights with GPU load and turns, faster as load rises; the iris is AI inference, shut when no brain is answering and opening wider the more requests run. Fan % and rpm stay on it.
- New 12 H LOAD graph under the gauges: the last 12 hours of GPU, CPU and RAM (one point a minute, kept across restarts).
- New small endpoints for these: /command/busy and /command/hist.
- The purple "Command" theme stays one of the 🎨 themes, like the others.

## 8.8 (2026-12-20)

- New ⌘ Command tab, the first tab: one screen for the whole machine. Ring gauges for every GPU (util, temp, power), segment meters for each card's VRAM, RAM and both disks, a CPU dial, the live brains with busy/free request lanes, "need attention", protection (Timeshift, code bundles, update, engine), mission control (next jobs) and an activity feed.
- Modes in one click: FOCUS (default brain only), SWARM (the swarm slot only, HIGH unless changed), CREATE (cards freed for Studio) and IDLE (everything unloaded). The current mode is also detected on its own.
- Timeline: the past 12 hours of GPU, CPU and RAM load (one sample a minute, kept across restarts in state/command.json) beside the next 12 hours of planned jobs.
- The GPU reader now follows every card, not just the first, ready for the V100S pair.
- Mini gauges sprinkled through the topbar (GPU load per card) and the top of Models, System, Harness and Backups; click any of them to open Command.
- New purple theme "Command" (🎨 button): violet and lavender on deep purple-black. Eight themes now.

## 8.7 (2026-12-17)

- llama.cpp b13436 and newer no longer built here: a new CUDA file pulls in GCC 12's AMX headers, which CUDA 12.0 cannot read, so every engine update (the nightly one too) stopped at the compile step. New engine patch `0002-cuda12.0-gcc12-pause.patch` fixes it, so updates move again and newer models load (Mistral 5 Nano / NemoChonk needs b13445 or later).
- The Quokka patch is rebased for the newer llama.cpp.
- Patches that ship with MONOLITH are now kept current on update (before, an older copy stayed in place).

## 8.6 (2026-12-17)

- New model types before llama.cpp has them: put a patch in `~/engines/patches/` and `monolith-engine build` applies it on every build, the nightly update too. If a newer llama.cpp no longer takes the patch, that update stops and the working engine stays (so the model keeps running). `monolith-engine status` lists the patches in the running build.
- `monolith-engine build --archs "70;86"`: build for cards that are not in yet (the V100s), so plug-in day needs no rebuild. The nightly update keeps whatever the running build covers.
- First patch: Matilda Quokka 1 (Maincode's 40B, `quokka` architecture), rebased onto the current llama.cpp.
- `monolith-gpu-check`: finds the engine when its path uses $HOME, reads which cards llama.cpp was built for and gives the exact rebuild command, and warns about a 590+ or open driver before the V100s arrive.

## 8.5 (2026-12-15)

- ENGINE BOOST: before PolyStrata loads, MONOLITH now waits until llama.cpp has really let go of the card. Unloading answered before the memory was free, so PolyStrata often failed with "no VRAM" on even a short chat.
- Only a long chat (16 KB or more) teaches the gate a length limit. A short chat that fails means the card was busy: PolyStrata is skipped 5 minutes, nothing is learned.
- Outside brain: `monolith-strata outside URL MODEL KEYFILE [backup]` adds any OpenAI-style API as `monolith-outside` (in every app's model list while ENGINE BOOST is on). With `backup` it also answers when the local brain cannot. The key stays in its own file (chmod 600). `outside off` removes it.
- `monolith-bakeoff`: asks every slot (or names you give, or an outside API) the same 12 checkable questions (math, facts, code that is run, formats, Spanish) and ranks them. Local brains are unloaded after.
- `monolith-gpu-check [--burn MIN]`: V100 plug-in day. Checks the board sees the cards, the driver (V100 needs the proprietary 580 driver; 590+ and the open module ignore Volta), PCIe links, memory errors, and that llama.cpp is built with CUDA 12 for Volta. --burn loads each card and watches heat and throttling.
- When a bigger card arrives, PolyStrata drops the small-card limits MONOLITH set for the 3050 (memory reserve, MTP off) by itself.

## 8.4 (2026-12-15)

- ENGINE BOOST: when PolyStrata runs out of card memory and says so inside a normal reply (a long chat on a small card), the gate now catches it and llama.cpp answers instead. You see the answer, never the error.
- The gate remembers how long a chat each slot fits in PolyStrata on this card. Longer chats go straight to llama.cpp, shorter ones keep the faster engine (state/strata-caps.json, learned per computer).
- A card-memory failure no longer benches PolyStrata for 5 minutes; only real crashes do.

## 8.3 (2026-12-15)

- The real reason every harness update "failed to start": with the harness switched off on the Harness tab, the update's test start was refused, so each update rolled back. The test start now runs the harness once on its own and stops it again, so updates go through while it stays off.

## 8.2 (2026-12-15)

- A plugin that needs a DSH part the new DSH no longer ships now holds DSH back too. The update log names any plugin update that did not land.

## 8.1 (2026-12-15)

- Nightly harness updates no longer try a DSH version that installed plugins say they can't run. The check now covers every installed plugin (DSH loads them all), GitHub ones included, not only the switched-on ones. This is why DSH 0.3.0-rc.2 failed its trial start and rolled back.
- A DSH version that fails its trial start is remembered and never tried again; the next newer release is.
- PolyStrata's nightly update no longer shows a false error: its setup lines went to the same output as its JSON answer. Setup lines now go to the log side, and the reader takes the last JSON answer.

## 8.0 (2026-12-15)

- New slot 🔓 UNCENSORED on the Models tab: never the default, it answers only when an app picks `monolith-uncensored`.
- Slots can carry an add-on (a LoRA .gguf) on top of their model: `monolith-models lora SLOT FILE|none`. The slot card shows it. A new model in the slot drops the old add-on.
- First use: Spellbreaker v2 (51 MB) on top of the normal Qwen4-35B-A3B makes the uncensored Qwen4, with no second 60 GB copy on disk.
- LoRA files are no longer listed as models. Loading a slot first unloads any other slot using the same model file. ENGINE BOOST leaves slots with an add-on to llama.cpp (PolyStrata cannot add a LoRA).

## 7.9 (2026-12-12)

- ENGINE BOOST on cards under 8 GB starts PolyStrata without its draft layer (MTP, ~1 GB): on the 6 GB card a long prompt still lacked 598 MiB with the expert cache already empty.

## 7.8 (2026-12-12)

- ENGINE BOOST on small cards: PolyStrata keeps 1.8 GB free on cards under 8 GB (1.2 GB under 12 GB), so a long prompt's buffers fit ("no VRAM for a prompt's buffers" on the 6 GB card made the first race fail).
- Updates restart the gate and running PolyStrata servers.

## 7.7 (2026-12-12)

- Open WebUI 0.14 keeps one database row per setting; the image link now handles that layout as well as the old one (no restart needed on 0.14).

## 7.6 (2026-12-12)

- The ENGINES panel shows whether Open WebUI's image generation is pointed at the image door.

## 7.5 (2026-12-12)

- Open WebUI's image generation gets pointed at the image door by root (the dashboard at start, every Open WebUI update, the nightly run): the MONOLITH user cannot use Docker, so the engines service could not do it itself.

## 7.4 (2026-12-12)

- ENGINES: one door for each kind of work, any system behind it, chosen on the Harness tab (🧩 ENGINES). Pictures are the first; video, speech, transcription, music and 3D plug in the same way.
  - The image door is an OpenAI-style images API on 127.0.0.1:8836 (the new monolith-engines service). Model "monolith-image" is whatever the dashboard selected, so changing the system or the model changes nothing in the apps.
  - Systems behind it: ComfyUI on this computer (MONOLITH's recipes; "auto" takes the best ready one) and any OpenAI-style image API (another computer, LocalAI, stable-diffusion.cpp's server, a cloud service: URL, key, model).
  - Fallback: if the selected system fails, another ready one answers (can be switched off).
  - Self-updating: nightly, each system updates and the selected model family pulls new versions of its files. Recipes carry their own download list, family and version, so a newer recipe that ships with MONOLITH is adopted by "auto" once its files are there.
  - Every image request goes through the door: the agents' draw_image (all harnesses), the Studio tab's quick draw, and Open WebUI's own image generation (pointed at the door automatically). The base prompt tells every model to draw pictures instead of describing them, and draw_image returns a Markdown image the chat shows (served at http://monolith/pictures/).

## 7.3 (2026-12-12)

- ENGINE BOOST: PolyStrata (the Strata engine, MIT) beside llama.cpp, with an Off / On / Auto switch on the Harness tab.
  - Off: nothing changes; llama.cpp answers the brain port exactly as before.
  - On / Auto: MONOLITH's new engine gate takes the brain port (18080) and llama.cpp moves behind it (18081). Every request passes straight through, streaming included, except chat requests for slots PolyStrata serves.
  - On sends those slots to PolyStrata. Auto sends a slot to PolyStrata only when a race on THIS computer showed it faster at a typical turn (3,000 tokens read, 400 written) by at least 10% with the right answer, and the race still matches the cards, driver, both engines and the model file; otherwise llama.cpp. Requests PolyStrata does not handle here (images, models it does not run) always stay on llama.cpp.
  - Auto races by itself when something changes (new GPU, driver, engine update, model file), only after 10 minutes without requests. "Race now" runs it on demand.
  - One engine on the card at a time: PolyStrata loads on demand and unloads llama.cpp's models first; a llama.cpp request unloads PolyStrata first; each waits for the other's running requests. PolyStrata unloads itself after 15 idle minutes.
  - If PolyStrata fails, llama.cpp answers that turn and PolyStrata is skipped for 5 minutes (counted as a fallback).
  - Install takes PolyStrata's latest release (its ready-made CUDA 13 engine; the CUDA 12 engine for V100 cards) and sets it up for every slot it can serve, using your model files in place: Unsloth's Qwen4-35B-A3B tiers directly, other Qwen4 builds and Inkling 2 Mini as custom GGUFs. Updated nightly with everything else.
  - Pictures (ComfyUI) unload PolyStrata too before drawing on a small card.

## 7.2 (2026-12-12)

- Pictures on the 6 GB card: ComfyUI could not even start while the brain held the GPU (it crash-looped). Before drawing on a card under 16 GB, MONOLITH now unloads the brain's models (the router loads them again on the next chat), waits for ComfyUI to come back, and says so in the result.
- Skills: failed actions (errors, held, non-zero exits, pictures that failed) no longer count toward "done 3 times". "3rd", not "3th".

## 7.1 (2026-12-12)

- ComfyUI on a small GPU: the first Z-Image picture ran out of GPU memory on the 6 GB RTX 3050 (shared with the brain; the text encoder alone is ~8 GB). ComfyUI now starts with --lowvram (weights move between GPU and RAM) when the biggest card is under 16 GB, and at full speed on big cards (the V100S). The service is rewritten when the cards change, on every ComfyUI update.

## 7.0 (2026-12-12)

- SKILLS: a new category of the neural net. Every skill is a neuron of kind "skill" wired (part_of) to a "Skill library" hub, and a standard SKILL.md (the open Agent Skills format) in ~/.agents/skills, copied to DSH, Hermes and Claude Code. Skills made by Hermes or by hand are mirrored into the net too.
- AUTO SKILL CREATOR: Hands logs what agents do. When the same action (on 3 separate occasions) or the same run of 2-4 actions happens 3 times, the agent is told to ask "I've done this 3 times now - should I make a skill for it?". Yes / Not now / Never, from the chat (skill_answer) or the dashboard's new 🧩 SKILLS panel. Similar actions match: same command and subcommand, same website, same folder and file type, same search subject.
- The first skill: how-to-make-a-skill (when to make one, naming, writing a description that triggers, steps with expected output and fixes, saving, wiring it in the net, improving it after use). Built from how Hermes Agent, Voyager and the Agent Skills spec do it.
- New Hands tools: skill_list, skill_get, skill_save (same name = improved, version +.1), skill_suggestions, skill_answer. memory_boot now lists every skill and any waiting suggestion.
- Base prompt: a SKILLS section (use a matching skill first, ask after 3 repeats, fix skills that were wrong).

## 6.9 (2026-12-12)

- The base prompt now tells every agent exactly HOW to save to the neural net on Supabase, step by step with real examples: look first (brain_recall), make a neuron for a person / place / thing / project (brain_write, with kind and weight), save single facts (memory_remember), update what changed, wire it (brain_link with a type and weight), cofire and reinforce, put dates on the agenda (agenda_add with the exact date format), and the terminal fallback (monolith-hands call) for harnesses without the tools.

## 6.8 (2026-12-12)

- This brain refuses in-place changes to a neuron's text, title or tags (its re-embedding trigger). So a text edit now makes a new version of the neuron, carries its synapses over and marks the old one superseded (the neural map follows it), and finishing an agenda item marks it superseded instead of editing its tags. A repeating item gets its next occurrence as a new item.

## 6.7 (2026-12-12)

- Brings in the base prompt's folder (6.6 needed the new updater to copy it) and applies it to every harness.

## 6.6 (2026-12-12)

- **Fixed: agents could not write to the neural net.** This brain only takes fact status confirmed / archived / rejected (MONOLITH sent "active"), stores importance 0 to 100 (tools say 1 to 5, now scaled) and keeps neuron weights as whole numbers (MONOLITH sent decimals like 100.0). Remembering, forgetting (now "archived"), writing neurons and reinforcing all work again.
- **The agenda: reminders and to-dos in the neural net.** `agenda_add` (title, due date/time, repeat daily/weekly/monthly/yearly, about = related neurons), `agenda`, `agenda_done`. Each item is a neuron whose weight rises as it comes due: 10 until two weeks out, then up in a straight line to 100 on the due time, staying 100 while overdue. Items due within two days come back in `memory_boot` at the start of every conversation. The resume timer refreshes the weights every 15 minutes. Repeating items move to their next date when done.
- **A base system prompt for every model and harness**: always remember people, places, things, dates and times; put dates on the agenda; check `memory_boot` and the agenda at the start; recall before answering; wire, cofire and reinforce neurons. It goes into DSH's and the shared AGENTS.md, the MCP instructions (DSH, Hermes), Open WebUI's MONOLITH models (only if you have not written your own system prompt there) and every swarm worker. Edit it in **Harness > 📜 Base prompt**.

## 6.5 (2026-12-12)

- The engine update compares against the release the running build was made from (recorded in the build), not the source checkout, so a rolled-back build gets rebuilt the next night.

## 6.4 (2026-12-12)

- Engine builds are self-contained (static libraries): newer llama.cpp releases put part of llama-server in a shared library, and after the build folder was moved into place the brain could not find it. The first nightly engine update caught this, rolled back by itself, and the brain kept running.

## 6.3 (2026-12-12)

- Open WebUI installed on a version tag (like `:v0.13.5`) now moves to the newest release tag (keeping variants like `-cuda`); before, it re-pulled the same old tag and said "already the newest".

## 6.2 (2026-12-12)

**Everything updates itself, every night.** After MONOLITH and the harness, `monolith-addons update-all` updates:
- Open WebUI (backed up, rolled back if the new one fails; 6.1)
- the brain engine: builds the newest llama.cpp release when there is one, restarts the brain, and puts the previous build back if the brain does not answer (`monolith-engine update` / `rollback`)
- ComfyUI and its node packs, Hermes, SearXNG (new image, same settings), the agents' browser (Playwright + Chromium), the hf download tool
- system packages (`apt upgrade`), with the NVIDIA driver and CUDA packages held exactly as installed; it says when a restart is needed and never restarts by itself
- snaps (Blender)

Harness > **Auto-update** shows the last run per part, with "Update everything every night" (on by default), "incl. Open WebUI" and "⬆ Update everything now".

## 6.1 (2026-12-12)

- **Open WebUI updates itself.** Every night with MONOLITH's own update (and from Harness > Open WebUI updates > ⬆ Update now): `tools/monolith-webui-update` pulls the newest image, stops Open WebUI, saves its whole data folder (chats, users, tools, settings) to `~/monolith-backups`, keeps the old image, recreates the container with exactly the same settings on the new image, waits for it to answer, and puts the old one back by itself if it does not. Keeps the newest 3 backups. `sudo monolith-webui-update rollback` goes back by hand. On by default; switch it off with the checkbox.

## 6.0 (2026-12-11)

- Downloads started by an add-on install (Z-Image-Turbo after ComfyUI) or resumed by the resume timer keep running after that job ends. Before, systemd stopped them together with the job, and the picture model showed as cancelled at 0 GB.

## 5.9 (2026-12-11)

- ComfyUI's install survives a dropping line: pip is upgraded first so a cut-off PyTorch download resumes where it stopped (`--resume-retries`) instead of starting the multi-GB wheels again from zero, with longer timeouts and more retries.

## 5.8 (2026-12-11)

- The resume timer switches itself on (the dashboard makes sure of it at start), so it works from the first update.

## 5.7 (2026-12-11)

- **Reboots no longer stop your downloads or installs.** A new timer (`monolith-resume.timer`, 3 minutes after boot and every 15 minutes) carries on every download that stopped by itself, including `hf download` runs started from the terminal, and finishes add-on installs a reboot cut off. Downloads you paused yourself stay paused.
- ComfyUI counts as installed only once its install has finished (a clone left by a cut-off install no longer looks done).
- `monolith-models resume-all` and `monolith-addons resume` do the same by hand.

## 5.6 (2026-12-11)

- Add-ons that install as you (ComfyUI, Hermes) start properly: the installer looked for `runuser` on your own PATH, which has no /usr/sbin.

## 5.5 (2026-12-11)

- Brings in the studio's picture recipes folder (5.4 needed the new updater to copy it).

## 5.4 (2026-12-11)

**The studio: pictures (ComfyUI) and 3D (Blender).**

- **Add-ons > 🎨 ComfyUI** installs ComfyUI in your MONOLITH folder (PyTorch built for CUDA 12.6, which covers both the 3050 and the V100s), with ComfyUI-Manager and ComfyUI-GGUF, runs it as a service on 127.0.0.1:8188, keeps models in `~/models/comfyui` (and sees MiniMax H3 in `~/models/minimax-h3`) and saves pictures to `~/Pictures/MONOLITH`. The first switch-on runs in the background and starts downloading **Z-Image-Turbo** (Alibaba, 6B, Apache-2.0, 8 steps) to draw with.
- **Add-ons > 🧊 Blender** installs the latest Blender (snap store; apt as a fallback).
- **🎨 Studio tab**: ComfyUI right in the dashboard, plus a quick-draw box.
- **Every agent and harness can draw and build**: Hands tools `picture_models`, `draw_image` (ComfyUI API, recipes in `studio/workflows/` and `~/.config/monolith/workflows/`) and `blender_run` (Blender Python in the background; waits for your OK unless allowed). New Hands switch: 🎨 Draw.
- **Downloads of any files**: `monolith-models get REPO DEST FILE[=SAVE]...` uses the same resumable, self-retrying downloader and shows in the Models tab. The bit-depth rule now also reads fp8 / int8 (8-bit) and fp4 / nvfp4 / int4 (4-bit, refused) file names.

## 5.3 (2026-12-11)

- A download whose file is already complete no longer loops on "Range Not Satisfiable": MONOLITH asks the server for the real size and finishes the file. (Inkling 2 Mini's vision file was listed 0.6 MB bigger than it is.)

## 5.2 (2026-12-11)

- Model downloads ride out a slow or flaky line by themselves: on a timeout or dropped connection they wait (10 s, growing to 2 minutes) and carry on from where the file stopped, up to 60 times, instead of stopping as "failed". (Gemma 4 and Inkling 2 Mini stopped overnight on read timeouts.)

## 5.1 (2026-12-11)

- Read-only git runs without asking even when pointed at a repo (`git -C ~/code/x log`, `rev-list`, `shortlog`, `grep`, `reflog`...). Pushes, commits and resets still ask. (Found by the first real swarm run.)

## 5.0 (2026-12-11)

- Brings in the swarm's roles folder (4.9 needed the new updater to copy it).
- No more "run ./install.sh" note after ordinary installer changes: updates already do those steps. The note now appears only when `INSTALL_REV` is bumped.

## 4.9 (2026-12-11)

**The swarm, after Gemini Neon.**

- **Named workers in parallel, then @verifier.** `tools/monolith-swarm` splits a job into named workers that run at the same time on your brain (3 at once by default, `MONOLITH_SWARM_PARALLEL`). Each worker uses MONOLITH Hands, limited to its role's tools, with the same permissions; held actions wait in Harness > Hands. Each one starts from your standing rules and a brain_recall on its task. Then @verifier checks every report (opens the files, reruns the commands, fetches the sources, recalls the neurons), marks each CONFIRMED / WRONG / UNCHECKED, writes the final answer, and strengthens the neurons that proved right together (brain_cofire) or weakens the wrong ones.
- **Roles as files**, like Neon's `.agents/agents/*.md`: researcher, coder, operator, librarian, verifier ship with MONOLITH; put your own (or your version of one) in `~/.agents/agents/`.
- **Every harness can coordinate one**: Hands tools `swarm_roles`, `swarm_start` (give the workers, or let the brain plan them), `swarm_status`; the `monolith-swarm` skill; `monolith-swarm` from any shell.
- **Harness tab > 🐝 SWARM**: give it a job and press Start; each run shows its workers, their tool calls and reports, and the verified final answer.

## 4.8 (2026-12-10)

- The agents' browser really opens on your desktop now (the display reaches Chromium at launch).
- about:, file: and other addresses with their own scheme open as typed.

## 4.7 (2026-12-10)

- The agents' browser finds your own desktop session (display and its key) so it opens as a window you can watch, instead of running unseen.
- Held actions now point to the right place: Harness tab > Hands (or the yellow badge).

## 4.6 (2026-12-10)

- Runs the 4.5 setup steps (browser install, `monolith-hands`, the Open WebUI tool); they need the new updater, which 4.5 brought in.
- Updates restart the browser service with the rest.

## 4.5 (2026-12-10)

**MONOLITH Hands: the same hands and the same brain for every harness and every model.**

- **One tool set, every door.** The agent on 8832 is now MONOLITH Hands, reachable as an MCP server (`monolith-agent.py mcp`, wired into DSH's profile and Hermes' config automatically), as Open WebUI's "MONOLITH Hands" tool, as an OpenAPI server, and from any shell (`monolith-hands call <tool> '<json>'`). A `monolith-hands` skill and the global AGENTS.md tell every model how to use it.
- **A real browser the agents drive** (`tools/monolith-browser`, Playwright + Chromium in MONOLITH's own folder, service on 8835): open, read the page with numbered [refs], click, type, keys, scroll, back, tabs, screenshots. It opens on your screen when it can, with its own profile. It refuses password and card fields.
- **Terminal with permissions.** Read-only basics run at once; everything else waits for your OK unless you allow it. A never-run list blocks the disasters.
- **Every file.** See and search the whole computer (by name and by text); write, edit, copy, move and delete (to the Trash) with permission. Approved changes are staged and applied exactly as shown.
- **Harness tab > 🖐 HANDS**: allowed / ask me / off for seeing, writing, editing, moving, deleting, the terminal and the browser; the list of commands that run without asking; everything waiting for your OK with Approve, Approve + always allow, and Reject. A yellow badge shows when something waits.
- **The neural net, properly.** New memory operations: `brain_recall` (search, then spread activation along the synapses, weight x synapse strength), `brain_neuron`, `brain_overview`, `brain_write`, `brain_link`, `brain_reinforce`, `brain_cofire` (fire together, wire together), `memory_edit`, `memory_forget`. Reading a neuron counts toward its use.
- **MONOLITH itself for the agents**: `monolith_info` and `monolith_do` (open tabs, play stations, pause, next, volume, themes, visualizers, system readings) and `library_search` (the offline books).

## 4.4 (2026-12-10)

- Runs the 4.3 Open WebUI hookup (it needs the new updater, which this release brings in).
- Switching the chat app to Open WebUI re-links MONOLITH Hands to the MONOLITH models.

## 4.3 (2026-12-10)

- **Open WebUI gets its hands back.** A new Open WebUI tool, MONOLITH Hands, gives the chat a terminal, your files and local git repos, private web search (SearXNG), web pages and the shared long-term memory, through the MONOLITH agent. It is installed and switched on for every MONOLITH model by the updater (`monolith-agent.py link`), so no key copying in Admin settings. Security and money commands still wait for your approval in the dashboard.

## 4.2 (2026-12-10)

- **Every session starts connected to memory.** A short MONOLITH memory section goes into the global instruction files harnesses read at the start of every session (`~/.agents/AGENTS.md`, and `~/.dsh/AGENTS.md` for DSH): read the standing rules, search before answering about the user, save durable facts. Your own text in those files is kept; only the marked section is managed.
- Switching Hermes on installs the memory skill for it straight away.

## 4.1 (2026-12-10)

- Harness tab, ADD-ONS: a 🧠 memory light (connected / offline).

## 4.0 (2026-12-10)

- **MONOLITH memory, one door for every harness and every model.** The memory database (the Supabase "brain") used to be reachable only through Open WebUI's monolith_brain tool, so switching the chat app to DSH (which stops Open WebUI) disconnected it and nothing else could use it. Now:
  - `monolith-memory.service` on 127.0.0.1:8834 holds its own copy of the key (`~/.config/monolith/memory.json`, copied once from Open WebUI's database file, even with Open WebUI off): `/search`, `/boot`, `/recent`, `POST /remember`, `POST /forget`.
  - **The monolith-memory skill** (`SKILL.md`) is installed for DSH (`~/.dsh/skills`), Hermes (`~/.hermes/skills`), the shared agent folder (`~/.agents/skills`) and Claude Code if present: when to read memory, when to write, what never to save.
  - `monolith-memory mcp` serves the same tools over MCP for harnesses that speak it.
  - The MONOLITH agent gets `memory_search` and `memory_remember`.
  - The Neural Net tab reads the key from the same place, so it works whatever the chat app is.
  - Command line: `monolith memory search ...`, `monolith memory remember "..."`.

## 3.9 (2026-12-10)

- Jobs started from the Terminal tab (a `nohup hf download ...`) keep running when MONOLITH updates; before, restarting the terminal service stopped them.

## 3.8 (2026-12-10)

- **Slot mode fix: models that do not fit the graphics card failed to load.** The slot file pinned `n-gpu-layers = 99`, which makes llama.cpp's automatic fitting give up ("already set by user, abort") and run out of graphics memory. Fitting now decides what goes on the card and what stays in RAM. The MTP speed-up helper is only switched on when the whole model fits on the cards (its buffers need room there).

## 3.7 (2026-12-10)

- The Models tab now finds models on every extra drive. One unreadable folder under /media (another user's drives) used to stop the whole scan, so models on a second drive did not show.
- PLAN.md: the living plan for the V100 build, models and downloads.

## 3.6 (2026-12-10)

- Terminal tab fix: Ubuntu's ttyd package starts its own password-login terminal on port 7681, which the tab was showing. MONOLITH's terminal moves to 7682 and the package's own service is switched off.

## 3.5 (2026-12-10)

- **`monolith engine build`** rebuilds the brain engine (llama.cpp) for every graphics card in the machine. The engine is compiled for the cards present at install time, so a card added later (a V100 next to an RTX 3050) needs this, or the engine cannot use it. It picks a CUDA 12 toolkit when a V100 is in (CUDA 13 cannot build for Volta) and keeps the old build until the new one works. `monolith engine status` shows what it was built for.
- The Models tab and the installer warn when the cards and the engine do not match.
- `MONOLITH_ENGRAM_CPU=1` keeps Qwen4's n-gram table in system RAM instead of on the cards (experimental; leaves more graphics memory for context).

## 3.4 (2026-12-10)

- **⌨ Terminal tab**: a real shell in the dashboard (ttyd), running as you, reachable only from this computer. Paste commands straight into MONOLITH; `sudo` asks for your password as usual. The update installs ttyd the first time.
- Opening `#models` or `#term` in the address bar now lands on that tab.

## 3.3 (2026-12-10)

- **Add-ons**, on by default, with switches in the Harness tab (ADD-ONS) and `monolith addons`:
  - **Private web search (SearXNG)** on 127.0.0.1:8888, in Docker. The MONOLITH agent searches through it (DuckDuckGo when it is off), and so does Hermes.
  - **Hermes agent** (Nous Research): tools, memory and skills, thinking with your own brain. Runs as the `monolith-hermes` service with its OpenAI-style API on 127.0.0.1:8642, so Open WebUI can use it as a model.
  - The Harness tab shows the two Open WebUI settings to paste (web search URL, Hermes connection and key).
- `./install.sh --no-addons` skips both.
- The brain now always tries for at least 64K context (it was 16K): Hermes refuses to run with less. Models that cannot hold that much get their own maximum.

## 3.2 (2026-12-10)

- **Quality floor.** Nothing below 8-bit is downloaded and nothing below 6-bit goes in a slot. The Library hides smaller sizes, `monolith models download` and slot changes refuse them, and installed models below the floor are marked. Change the limits in `~/.config/monolith/model-rules.json` (`{"min_download_bits": 8, "min_run_bits": 6}`).

## 3.1 (2026-12-10)

- **☢ APOCALYPSE slot**, a fifth slot for the biggest model you own, even one larger than graphics memory plus RAM. It is never the default: it runs only when an app asks for `monolith-apocalypse` (DSH, Open WebUI and the API all list it). Experts stay in the model file and are read from disk as needed, with a fixed 32K context (`MONOLITH_APOC_CTX`), so expect minutes per answer. Keep it on a fast NVMe drive.
- The Library marks such sizes "reads from disk (APOCALYPSE only)".

## 3.0 (2026-12-10)

- **Downloads: Stop, Resume and Remove on every row.** Remove stops the download and deletes only its unfinished files. Downloads started with `hf download` are grouped into one row per size (not one per file), can be stopped and, once MONOLITH has seen them running, resumed with the same command. Finished downloads come first, then the ones downloading, then paused or stopped ones.
- **Delete installed models** (🗑, refused while a slot uses it).
- Models that fit graphics memory plus RAM are marked GPU + RAM (a 62 GB Q8 on 6 GB + 64 GB was wrongly called too big). The Library lets you download sizes too big for the machine today, with a warning, for cards that are on their way.

## 2.9 (2026-12-10)

- **New Models tab.** Four brain slots, **LOW · MEDIUM · HIGH · ULTRA**. Drag an installed model onto a slot (or pick it from the list) and the brain serves it: each slot shows loaded / loading / idle, with Load now and Unload. The strongest filled slot is the DEFAULT, the name every app already uses (`qwen4`).
- **The slots reach every chat app.** With any slot filled, the brain runs llama.cpp's router: one server that loads each slot when it is asked for and unloads the least used one when memory runs short. Open WebUI and any OpenAI app see `monolith-low` … `monolith-ultra`; DSH gets them as the **MONOLITH** provider in its model picker (with vision only on models that have their vision file); the agent and the night run use the DEFAULT. Clear every slot to go back to one model.
- **Everything on disk:** every `.gguf` model in `~/models`, extra drives (`<drive>/monolith/models`) and `MONOLITH_MODELS_DIRS`, split files counted once, with size, quant, context, vision, MTP and whether it fits your cards.
- **Downloads:** live progress, speed and time left, Pause / Resume. Also shows downloads started with `hf download`.
- **Library:** search every GGUF repo on Hugging Face, most downloaded first. Each size is marked all-on-GPU, GPU + RAM, or too big for this machine, with the best fit highlighted. One click downloads it (with its vision file) into `~/models`.
- `monolith models` shows the slots and downloads; `monolith models assign ultra <file>` and the rest of `monolith-models` work from the terminal.

## 2.8 (2026-12-10)

- **One-command install on a fresh machine.** `./install.sh` now builds the brain engine (latest llama.cpp release, CUDA for your cards or CPU only), picks the biggest Qwen4-35B-A3B that fits your graphics memory plus RAM (Q8 62 GB down to Q2 28 GB), downloads it with its vision file (resumable), and writes speed settings tuned for the machine. Installs curl/git/python3 when missing. The chat app defaults to DeepSeek Harness unless Open WebUI is already there.
- **Context autotune.** `MONOLITH_CTX=auto` (new installs): at every start llama.cpp measures free memory and takes the biggest context that fits (never below 16K). DSH and the dashboard read the real number from the brain. `monolith restart` restarts DSH too.
- Self-improvement only targets a GitHub repo you can push to.

## 2.7 (2026-12-10)

- **Vision.** The brain loads the model's vision file (mmproj, next to the model or one folder up) by itself, so it can read images. On cards under 12 GB the vision part runs on the CPU. Until the file is there, images sent through DSH are swapped for a short note instead of failing the turn.

## 2.6 (2026-12-10)

- **Harness updates.** MONOLITH watches DSH and every plugin for new releases. DSH only moves up when every plugin you have on supports the new version (otherwise it says which ones it is waiting for); plugins move to their newest release that fits. Each update gets a trial start and rolls back by itself if DSH doesn't come up clean. **UPDATE READY** banner with Update harness in the Harness tab; **Update the harness every night** (on by default, right after the MONOLITH update). Updates never move DSH backwards.
- **Auto-hiding bottom menu.** After 10 seconds unused it swells, then shrinks into a glowing neon line in your theme colour. Hover the line (or press 1 to 9) to bring the menu back.
- **Music player:** full size again, a mute button (remembered), the small text is gone (hover for the song), drag it by the grip or the equalizer bars, double-click it to open Music.

## 2.5 (2026-12-10)

- **Neural core boot screen.** While the brain loads its model, the chat tab shows a live 3D brain of light particles assembling itself, firing synapses, a neon HUD with the real model, size, GPU and context, a log, and a progress bar that learns how long your brain takes to load. A NEURAL CORE chip in the top bar shows progress from any tab. It flashes LINK ESTABLISHED and opens the chat when the brain is ready.

## 2.4 (2026-12-10)

- DSH no longer fails with "Loading model" right after the brain restarts: the relay holds the message until the brain is ready (up to 5 minutes).

## 2.3 (2026-12-10)

- **Updates.** Click the version badge: Check for updates, see what's new, Update now. **Update every night** (on by default, 06:47, after the self-improvement window). Every update is health-checked and rolls back by itself if the dashboard doesn't come up. The badge glows green when an update is waiting.
- **Floating music player.** Bottom-right by default, drag it anywhere by the grip on its left, it lifts while dragging and settles with a bounce where you drop it. The spot is remembered (double-click the grip to send it back to the corner).
- **DSH chats work with Qwen4.** Qwen4 only knows the thinking levels off, low, high and xhigh; MONOLITH now defaults DSH to high and translates "medium".

## 2.2 (2026-12-10)

- **Extension store** in the Harness tab: every public DSH plugin directory merged (about 17,000 plugins), searchable, with categories, stars, screenshots from each README, and one-click **Add extension** / **Remove**.
- **Only what works.** Each plugin's own manifest is checked against the DSH you actually run; incompatible ones are hidden by default.
- **Risk badges** (runs code while installing, talks to the internet, runs shell commands, deny-listed); risky ones ask before installing.
- **Context cost.** A small relay between DSH and the brain measures how many tokens DSH sends with every message and what each plugin adds.
- **Your own thumbs and notes** on every extension.
- **One chat app.** Pick DeepSeek Harness or Open WebUI in the Harness tab; the 🤖 MONOLITH tab shows that one and the other is stopped (and stays stopped after a reboot).
- Bottom menu centered; music player separate, smaller, bottom right.
- **Open DSH works from http://monolith.** DSH's sign-in cookie only survives a same-site arrival, so DSH now opens under the same name as the dashboard.

## 2.1 (2026-12-10)

- **Harness.** DeepSeek Harness (DSH) installs with MONOLITH and runs on the brain, as a service on `127.0.0.1:3080` with its own private Node.js.
- **Harness tab.** Switch DSH and each of its 12 plugins on or off; all on by default. Also `monolith harness`.
- **`./purge.sh`.** Removes every installed piece of the old Ornith setup and of MONOLITH (backed up first, data kept), for a clean reinstall.

## 2.0 (2026-12-09)

First public release. Everything that used to be called Ornith is now MONOLITH.

- **One repo, one installer.** Dashboard, self-improvement, agent tools, helper tools, voice and services all live here; `./install.sh` sets up everything and upgrades an existing Ornith setup in place (with a full backup first).
- **The brain replaces Ollama.** Self-improvement and voice talk to any OpenAI-compatible server (llama.cpp's `llama-server` by default).
- **Nightly self-improvement, switched on in the dashboard.** Waits for idle, loads the most capable model profile that fits, runs its cycles, and restores the daytime model before morning.
- **Approval gate.** Changes and commands that touch security or money wait for Approve / Reject in Settings > MONOLITH.
- **Agent tools.** Web search, web pages, terminal and files for the chat, as an OpenAPI tool server.
- **Model profiles** in `~/.config/monolith/models`, pointing at a model file or its folder.
- **Chat is the first tab** of the dashboard.
- Paths, ports and names come from `/etc/monolith/monolith.conf` instead of being hardcoded.
- Speed defaults for small GPUs: prompt reading on the GPU (7 to 105 tok/s on an RTX 3050), MTP drafting, prompt reuse.
- Tests and CI for the self-improvement loop, the approval gate and the agent.

## 0.1 (2026-12-08)

- `monolith-brain` service, `monolith` command, `http://monolith` front door.
