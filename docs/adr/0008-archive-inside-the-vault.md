# 0008. An archive inside the vault

The owner asked for this on 2026-12-23. It changes [ADR 0005](0005-intake-zones-and-archive-access.md) and
[ADR 0007](0007-shared-intake-notes-and-books.md). Where they differ, this one applies.

## What goes where

| Came through | Private archive, never shown to an AI | **vault/13-Archive** |
|---|---|---|
| Shared Intake, or history the owner shared | The original file | Books: the whole file under its own name. Conversations and documents: the full text, cleaned. |
| Private Intake | The original file | Only the cleaned text the owner approved |

- **Books, Conversations** and **Documents** are its folders. A book that came in parts has a folder of its own.
- Notes link to these files with ordinary vault links, so they appear in the graph. **vault colors** gives them a color.
- Pictures and short PDFs go in once an AI has described them. A PDF whose text held a sensitive detail stays in the private
  archive, and only its cleaned text goes in.
- **View original** on a note from Private Intake still opens the private original, for the owner only. **View cleaned copy** is
  the one in the vault.

## What an AI may read

The MCP tool **read_original** returns the full cleaned text behind a summary or source. **read_book** and **search_books** do the
same for books. **list_originals** shows the files that no note links to and which app each chat came from. A note links to a whole
book or conversation by its code, such as [label](b002). Nothing is ever written into the archive folder. Hiding a note from cloud models also hides its original. Links into the private archive are still removed.

**share remove CODE** takes a conversation out of the vault with its card and copy, and keeps it out when a newer export brings it again.
The private archive keeps the original, because one file there can hold many conversations.

## How it stays safe

- The fixed rules remove sensitive details when a file is written. They are imperfect, as ADR 0005 says.
- Old text is made inert: it cannot load pictures, run HTML, or add its own links and tags to the graph.
- Every copy is compared with the archive. **validate** reports a file that has gone missing, and **pkv vault archive** puts it back.
- The files are copies. Marking up a PDF in Obsidian does not touch the archived book.

## Limits

Books take their space twice. A link by code to a book that came in parts opens its first part. The book's own page links to all of them.
Editing a conversation file by hand is not protected: a newer export of the same conversation replaces it.
