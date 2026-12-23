# 0007. Drop-anything intake, drawn-out notes and books

The owner asked for this on 2026-12-22 and 23, after accepting the first topic pages. It extends
[ADR 0005](0005-intake-zones-and-archive-access.md) and [ADR 0006](0006-topic-pages.md). Where they differ, this one applies.

## Folders in the vault

| Folder | Holds |
|---|---|
| 00-Topics, 01-Summaries | The pages described in ADR 0006 |
| 02-Projects to 08-Requirements | Notes drawn out of the summaries: projects, ideas, concepts, research, decisions, questions, requirements |
| 09-Indexes, 10-Sources, 11-Inbox, 99-System | Generated lists, source cards, manual drafts and the registry |
| 12-Books | A page for each book, with chapter pages below it |

**pkv vault renumber** moves an older vault to these names. It backs the vault up first and rewrites every link.
**pkv vault colors** colors the Obsidian graph by kind. Obsidian must be closed, because it saves its own settings on exit.

## Drawn-out notes

An AI writes these from summaries, never from other drawn-out notes, and each must link to its topic. A status such as
**proposed** describes the idea itself, so the note is visible at once. **pkv note remove** takes a note out and keeps a copy.

## Shared Intake

**pkv intake sort**, or the MCP tool **sort_shared_intake**, takes whatever the owner drops in.

- It recognizes chat exports, Google Keep notes, documents, Word files and PDFs. Text goes to the archive and is shared for filing.
- A picture or other file without text stays in the folder until an AI has looked at it and saved a description.
- Every file is copied into the archive and checked there before it leaves the folder. Programs are never run.
- Shared copies now live in **private-data/operations/shared** and reach an AI only through the tools.
- **pkv import codex** and **pkv import claude-code** read those apps' local history. Automated reviews are left out.

## Books

- An EPUB, a PDF of at least 80 pages, or any PDF in a folder named Books counts as a book.
- The page texts stay in **private-data/operations/books** with a local search index. Scanned pages go through the text
  recognition built into Windows, offline. PDF reading uses the pinned **pypdfium2** package.
- An AI writes a page about each book in its own words, up to 30,000 characters. Books link to only one or two topics.
- Pictures on a book page are cut out of the archived book by this software. Other embeds remain refused.
- A cloud model that is connected to the vault can read and search the owner's book texts.

## Limits

Text recognition garbles equations and tables, so an AI must check them on the page picture. Titles and authors come from
file names and can need **pkv books rename**. Dates on shared copies follow the clock of this computer.
