# 0005. Intake zones and archive access

**Extended by [ADR 0007](0007-shared-intake-notes-and-books.md) and changed by [ADR 0008](0008-archive-inside-the-vault.md).**

The owner approved this design on 2026-12-22. It adds one written exception to
[ADR 0003](0003-local-only-deployment.md). Everything else stays local.

**Amended the same day.** [ADR 0006](0006-topic-pages.md) lets cloud models read every approved note
that is not hidden. Where the two differ, 0006 applies.

## Folders

Both intake folders are under **private-data/intake**, with desktop shortcuts.
They should be mostly empty. A processed original moves to the archive.

| Folder | Who may read it | What happens |
|---|---|---|
| Shared Intake | Cloud or local models | The fixed rules remove sensitive details, and the text becomes a vault note. |
| Private Intake | Local models only | The fixed rules and a loopback model remove sensitive details. The owner reviews the draft before it enters the vault. |
| Archive | The project's own software and the owner | Holds every original. Models do not browse it. |

**The exception:** cloud models may process files in Shared Intake and read notes
made from them. They may also read a note the owner marks **shareable**. This
covers no other private data and does not permit sync, remotes, telemetry or
hosted indexes.

## Sensitive details

- Emails, phone numbers, passwords, API keys, tokens, card numbers, government
  IDs, addresses and account numbers must stay out of the vault.
- Redaction is imperfect, so owner review is required for Private Intake.
- If the local model is unavailable or fails, the private file stays in intake.
- Private filenames are not printed, or used in vault titles or paths.

## Originals

- The software copies a file to the archive, checks the bytes, then deletes the
  intake copy. A mismatch keeps the intake file.
- The software still reads the archive to verify quotes, build indexes and make
  backups. Local extraction may read an original to make proposals. No model
  gets it back afterwards.
- **View original** opens a readable copy in **archive/originals**. Its name is
  random and carries no title. The search index and MCP server remove the link,
  the batch reference and source-card paths before returning text.
- Obsidian passes file links to Windows without the part after **#**. It also warns
  about HTML files on every click. Plain text opens directly. A link to one
  message therefore opens a text copy with that message at the top.

## Cloud and local clients

The MCP server treats a client as cloud unless it is started with **--audience
local**. A cloud client sees Shared Intake notes and shareable notes. A local
client sees all approved notes. Existing conversations stay hidden from cloud.

## Limits

A folder name or rules file cannot stop a program that has the owner's file
access. Claude Code has deny rules for the private folders. Those rules cover its
file tools, not every program it could launch. Other AI apps need their own
blocks. Moving a file also does not erase copies the owner keeps elsewhere.
