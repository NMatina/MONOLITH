---
name: how-to-make-a-skill
description: How to turn something done more than once into a reusable MONOLITH skill (a SKILL.md every harness and model can load), and how to improve a skill that turned out wrong. Use when the user says yes to "should I make a skill?", asks to make, save, write, fix or improve a skill, or when the same task keeps coming back.
metadata:
  version: "1.0"
  made-by: monolith
---

# How to make a skill

A skill is a saved procedure: the steps that worked, written so the next agent (any model, any harness) can repeat them without working it all out again. It lives as `~/.agents/skills/<name>/SKILL.md` (copied to DSH, Hermes and Claude Code too) and as a neuron of kind `skill` in the neural net, wired to the Skill library.

Agents only see each skill's **name and description** until a task matches; then they load the full steps with `skill_get`. So the description decides whether the skill is ever used, and the steps decide whether it works.

## When to make one

- MONOLITH saw the same action, or the same run of actions, 3 times and asked "should I make a skill?", and the user said yes.
- The user asks for one ("make that a skill", "save how you did that").
- A task took real trial and error and the working path is now known: a fix, a setup, a workaround, a correction the user gave.

Do not make one for a one-off, for something any model already knows, or for a single fact (that goes in the neural net with `memory_remember` or `brain_write`).

## Step by step

1. **Ask first.** One line: "I've done this 3 times now - should I make a skill for it?" Record the answer with `skill_answer` (yes / not now / never).
2. **Check it does not exist.** `skill_list`. If a skill already covers it, improve that one instead (same name; see "Fixing a skill").
3. **Gather what actually worked.** Look at what was done (the examples `skill_answer` returns, the conversation, `brain_recall` for related neurons). Keep only the steps that worked; drop dead ends.
4. **Generalize.** Replace this time's specifics with placeholders: "the file the user names", "<repo folder>", "the model to download". Keep real constants that never change (ports, paths MONOLITH always uses, command names).
5. **Name it.** Lowercase words with single dashes, at most 64 characters, says what it does: `fix-wifi-drops`, `add-model-to-router`, `charter-quote-email`.
6. **Write the description** (one or two sentences, at most 1024 characters, no `<` or `>`):
   - what it does, AND
   - when to use it, with the words the user would actually say ("Use when the user asks to ..., says ..., or when ...").
   - Write it in the third person ("Restarts the brain...", not "I restart...").
7. **Write the steps** in Markdown:
   - A one-line purpose at the top.
   - Numbered steps, each one action, with the exact command or tool call (`run_command`, `browser_open`, `edit_file`...).
   - What success looks like after the key steps (the output to expect), so the next agent can tell it worked.
   - "If it fails" notes: the errors seen before and what fixed them.
   - Anything that needs the user's OK (security, money, deleting) says so: it will be held in the dashboard.
   - Keep it under about 300 lines. Long reference material goes in a separate file in the same folder (for example `reference.md`), named in the steps, so it is read only when needed.
8. **Save it:** `skill_save {"name": "...", "description": "...", "instructions": "<the Markdown steps>", "pattern_id": "<id from the suggestion, if any>"}`. It goes to every harness and into the neural net, starting at version 1.0.
9. **Wire it** to what it is about: `brain_link {"from_slug": "<the skill neuron from the save result>", "to_slug": "<project, place or tool neuron>", "type": "about"}`.
10. **Tell the user** its name in one line, and that any agent will use it next time.

## Fixing a skill (it gets better with use)

When a skill's steps were wrong, out of date, or missed a case:

1. Do the task the right way.
2. Right after, `skill_get` the skill, correct the steps (add the new "If it fails" note), and `skill_save` it with the **same name**. The version goes up by .1 and the neural net keeps the old version linked to the new one.
3. `brain_reinforce` it +1 when it worked as written, -1 when it misled you.

## Never

- Never put passwords, API keys, tokens, card or account numbers in a skill. Say where the user keeps them instead ("needs the HF login: hf auth login").
- Never make a skill without the user's yes, and never change MONOLITH's built-in skills (monolith-memory, monolith-hands, monolith-swarm, how-to-make-a-skill).
- Never copy a whole conversation into a skill: only the steps that work.

## Example

Done 3 times: `run:git pull` then `run:monolith-update apply`.

```
name: update-monolith-from-git
description: Pulls the newest MONOLITH code and applies it on this computer. Use when the user asks to update MONOLITH, get the latest version, or apply a new release.
```

```markdown
# Update MONOLITH from git

1. run_command `git -C ~/Documents/code/monolith pull` - expect "Fast-forward" or "Already up to date".
2. run_command `sudo monolith-update apply` - held for the user's OK (it uses sudo); tell them it waits in the dashboard.
3. After approval, check_approval; success ends with the new version number.

If it fails: "local changes would be overwritten" means the user edited files there; ask before stashing.
```
