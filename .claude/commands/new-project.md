---
description: Start a new Agent PM project from the owner's freestyle brief
---

The owner wants to start a new project. Follow the "new project" section of `AGENTS.md`:
take their freestyle description ($ARGUMENTS, or ask for it), run
`python pm.py new-project --non-interactive --brief <file>`, relay the questions, pass the answers
with `--session <ID> --answers <file>`, show the draft, and run `--approve` only after they agree.
