# Instructions for coding agents (Codex, Antigravity, Claude Code and others)

This repository is **Agent PM Engine**. When you work in it, follow these rules.

## "new project" / "start new project"

When the owner types **`new project`** or **`start new project`** (with or without a description):

1. If they didn't include a description, ask them to describe the project **in their own words**
   (what it is, why it matters, what they want to reach) or to point you to a text file. Don't ask
   for a fixed format.
2. Save the description to a temporary text file (e.g. `brief.tmp.md`) and run:
   ```
   python pm.py --data-dir "<PM_Data folder>" new-project --non-interactive --brief brief.tmp.md [--path "<project folder>"]
   ```
   Use the same `--data-dir` the owner uses (default `C:\PM_Data`, or ask once).
3. The command prints `SESSION <ID>` and either **questions** or a **draft**:
   - Questions: show them to the owner exactly, collect the answers in one message, save them to a
     file and run `... new-project --session <ID> --answers answers.tmp.md`.
   - Draft: show it to the owner. If they want changes, save their words to a file and run
     `... new-project --session <ID> --change change.tmp.md`. When they approve, run
     `... new-project --session <ID> --approve`.
4. Delete the temporary files afterwards. Never write into the owner's real project folder.

## Other owner requests

- Remove / rename / change folder of a project: `pm.py remove <slug>`, `pm.py rename <slug> <new>`,
  `pm.py set-path <slug> <folder>`.
- Status: `pm.py status`. Waiting changes: `pm.py changes`, then `pm.py approve <ID>` / `reject <ID>`.

## Working on the engine's code

- Run the tests before committing: `python -m unittest discover -s tests`.
- Design decisions live in `future-improvements/` (`APPROVED_DECISIONS.md` wins over older proposals).
