# Snip docs

Two sets of docs, for two kinds of readers.

| Folder | For | Start with |
|---|---|---|
| [`human/`](human/README.md) | People who want to understand, run or use Snip | [`human/README.md`](human/README.md) |
| [`agent/`](agent/README.md) | AI coding agents, and people who want every detail | [`../AGENTS.md`](../AGENTS.md), then [`agent/README.md`](agent/README.md) |

- **`human/`** is short and simple: how to start, how it works, every feature, the API, the database, how it
  grew, troubleshooting and a glossary.
- **`agent/`** is complete: every table, flow, message, setting and rule, and how the project grew. Its
  [`guardrails/`](agent/guardrails/README.md) folder lists what must never be broken.
- Each agent page says which commit it was checked against. If the code and a page disagree, the code is right:
  fix the page in the same change.
