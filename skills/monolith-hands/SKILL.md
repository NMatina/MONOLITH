---
name: monolith-hands
description: Use MONOLITH Hands on this computer - the terminal, every file (read, search, edit, move, delete), a real web browser you can drive, web search, the shared neural net (neurons, synapses, weights), the dashboard's tabs, music, visualizers and the offline library. Use it whenever a task touches this computer, the web, the user's memory, or MONOLITH itself.
---

# MONOLITH Hands

One set of hands for every model and harness on this computer. Your harness may list these as tools
(`mcp__monolith__<tool>` in DSH, `monolith` MCP tools in Hermes, "MONOLITH Hands" in Open WebUI).
If it does not, call them from any shell:

```bash
monolith-hands tools                                   # list every tool
monolith-hands call <tool> '<json arguments>'
```

## Permissions
`monolith-hands call hands_rules` shows what runs at once. Anything else is HELD: tell the user it waits in the
MONOLITH dashboard (Harness tab > Hands), then `check_approval` with the id. Never try to get around a hold.
Passwords and card numbers are typed by the user, never by you.

## The neural net (use it every session)
- start: `memory_boot` (standing rules, follow them)
- before answering about the user or their world: `brain_recall '{"query":"..."}'` (follows synapses to related neurons, strongest first)
- open one neuron: `brain_neuron '{"slug":"..."}'`
- the user states something durable: `memory_remember` (a fact) or `brain_write` (a rule, project, person, lesson)
- wire knowledge: `brain_link '{"from_slug":"a","to_slug":"b","type":"depends_on","weight":1.5}'`
- after an answer that used several neurons: `brain_cofire '{"slugs":"a,b,c"}'` (fire together, wire together)
- something proved right or wrong: `brain_reinforce '{"slug":"a","amount":1}'` (negative to weaken)
- correct or retire a fact: `memory_edit`, `memory_forget`

## Terminal and files
`run_command`, `list_dir`, `search_files` (by name and/or text, whole computer), `read_file`, `write_file`,
`edit_file` (exact unique text), `move_path`, `copy_path`, `make_folder`, `delete_path` (goes to the Trash).

## The web
`web_search`, `fetch_url`, and a real browser: `browser_open` -> read the page and its numbered [refs] ->
`browser_click {"ref":"7"}`, `browser_type {"ref":"3","text":"...","submit":true}`, `browser_key`, `browser_scroll`,
`browser_back`, `browser_tabs`, `browser_screenshot`. The user can watch it on screen.

## The studio
`picture_models` (which picture recipes are downloaded), `draw_image {"prompt": "..."}` (ComfyUI on this GPU; PNGs land in
~/Pictures/MONOLITH; describe subject, setting, light, style, any text), `blender_run {"script": "<bpy python>"}` (Blender in the
background for scenes, models and renders; waits for the user's OK unless allowed).

## MONOLITH itself
`monolith_info` (tabs, stations, visualizers, themes, readings, approvals), `monolith_do` (open_tab, play_station,
pause_music, next_song, set_volume, set_theme, set_visualizer, get_stat), `library_search` (offline books and
Wikipedia, works without internet).
