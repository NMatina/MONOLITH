---
name: monolith-swarm
description: Split a big job across a MONOLITH swarm - named workers (researcher, coder, operator, librarian, or the user's own roles) that run at the same time on the local brain with MONOLITH Hands and the neural net, then @verifier checks them. Use for jobs with parts that can run side by side, or when the user says swarm.
---

# MONOLITH swarm

You are the coordinator. Workers do the parts; @verifier checks them; you give the user the verified answer.

1. Look at the roles: `swarm_roles` (or `monolith-swarm roles`).
2. Split the job into 1 to 5 parts that can run at the same time without waiting for each other.
   Name each worker for its part (kebab-case) and give it one role and one concrete task.
3. Start it: `swarm_start` with `goal` (the whole job) and `workers`, a JSON list:
   `[{"name": "find-radios", "role": "researcher", "task": "..."}, {"name": "check-budget", "role": "librarian", "task": "..."}]`
   Leave `workers` empty and the brain plans them itself.
4. Follow it with `swarm_status {"id": "..."}` until its state is `done`, then report @verifier's final answer,
   saying which results were CONFIRMED and which were not.

From a shell: `monolith-swarm start "<goal>" '<workers json>'` and `monolith-swarm status <id>`.

Every worker starts from the user's standing rules and a brain_recall on its task, uses only its role's tools,
and its held actions wait for the user in the dashboard (Harness > Hands). Runs show live in Harness > Swarm.

Roles are markdown files with frontmatter (name, description, tools, optional slot) in `~/.agents/agents/`;
a file there with the same name as a shipped role replaces it.
