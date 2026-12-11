---
name: monolith-memory
description: Read and write the user's long-term memory on this MONOLITH computer. Use it at the start of a session, before answering anything about the user, their businesses, projects, people or preferences, and whenever the user says something worth keeping or asks you to remember or forget something.
---

# MONOLITH memory

This computer keeps one long-term memory for every model and every harness (Open WebUI, DSH, Hermes, the MONOLITH agent). It lives in a local database; you reach it through a small service on this computer. Nothing leaves the machine.

## How to reach it

Use the memory tools if your harness lists them (`memory_search`, `memory_remember`, `memory_boot`, `memory_recent`). Otherwise use the terminal:

```bash
# start of a session: the rules the user wants followed
curl -s http://127.0.0.1:8834/boot

# look something up (any words; every word must match)
curl -s "http://127.0.0.1:8834/search?q=bookingsoftware+tenant"

# newest facts
curl -s "http://127.0.0.1:8834/recent?n=10"

# save one fact
curl -s -X POST http://127.0.0.1:8834/remember -H 'Content-Type: application/json' \
  -d '{"fact":"Nick wants all local models at 8-bit or better","about":"models","category":"preference","importance":4}'

# hide a fact that is wrong (by its id from search/recent)
curl -s -X POST http://127.0.0.1:8834/forget -H 'Content-Type: application/json' -d '{"id":123}'
```

The same is available as `monolith-memory search|remember|boot|recent|forget` on the command line.

## When to read
- At the start of every session: `boot`, and follow those rules.
- Before answering anything about the user's world (people, businesses, projects, machines, preferences): `search` with two or three distinctive words. Check before saying you don't know.

## When to write
- The user tells you a durable fact, a decision, a preference or a correction, or asks you to remember something: `remember`, one fact per call, in plain words, with `about` (who or what it is about) and `importance` 1 to 5.
- Never save passwords, keys, card or account numbers, or anything the user asked you not to keep.
- Don't save your own guesses or advice as facts: only what the user said or decided.
- The user says something is wrong or asks you to forget it: `forget` that fact's id, then `remember` the corrected version if there is one.

## Good facts
- "Nick's MONOLITH has 2x Tesla V100S 32 GB arriving Dec 2026" (about: MONOLITH, importance 3)
- "Never use em dashes in anything written for Nick" (about: writing, category: preference, importance 5)
