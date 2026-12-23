# 0006. Reviewed summaries and topic pages

**Extended by [ADR 0007](0007-shared-intake-notes-and-books.md).**

The owner asked for this on 2026-12-22 after reviewing short per-conversation
proposals. It replaces that format and changes who may read the vault.

## Two separate jobs

**1. Summarize and clean.** Only a model on this computer does this.

- It reads whole conversations, with up to 32,768 tokens of context, and writes one
  in-depth summary for each. Small talk produces nothing.
- Fixed rules clean the text before the model reads it. The model and the fixed rules
  then check the finished summary.
- Each summary waits as a draft in **private-data/operations/review** until the owner
  approves it. This applies to Private Intake and to archived conversations.

**2. Organize.** Any AI may do this, as often as the owner likes, including cloud models.

- It works through the vault's MCP connection, started with **--organize**. It reads approved
  notes and maintains topic pages. It never sees an original.
- Conversations about one subject feed one page. Each topic has a folder:
  **Topics/Name/Name.md**. A page has a limit of 10,000 characters. Beyond that, sections
  move into subtopic folders and the main page keeps a summary and a link.
- Topic pages do not need approval, because they come only from approved notes.

## Conversations the owner shares

The owner may open chosen conversations to cloud models, for example ones that a cloud
provider already holds. On 2026-12-22 the owner did this for the archived Claude conversations
and accepted 10,000 characters as the page limit.

- **pkv share create --allow-source** writes copies to **Shared Intake/Conversations**, cleaned by the fixed rules.
  The originals stay in the archive, and models see a short code instead of an archive reference.
- Any AI may then write the summaries as well as the topics. These enter the vault directly, and the
  owner reviews the result there. Every change keeps the earlier version.
- **pkv share finish** removes the copies once the owner accepts the result.
- [The filing guide](../../src/pkv/filing-guide.md) is the method. The MCP tool **get_organizing_guide** returns the same file.
- Each topic has one category: project, idea, concept, research, troubleshooting or how-to. It is stored
  as a tag, so the vault's indexes and Obsidian can group by it.

### Claude Code history

**pkv import claude-code** archives the chat files Claude Code keeps on this computer. The files there stay in place.
The archive holds each whole file. The readable conversation keeps what the owner and Claude said, including messages sent
while Claude was working and answers given with buttons. It leaves out tool calls, tool output, hidden reasoning and app notices.
Text written by another session is labelled as such. When the reader improves, importing again reads the same files anew.
The owner approved this history on 2026-12-22, except the chat that develops this project.

Sharing needs the owner's approval for each account. Private Intake is unaffected.

## Who may read what

| | Local model | Cloud model |
|---|---|---|
| Private Intake and the archive | Only to write or clean a summary | Never |
| Conversations the owner shared | Yes | Yes |
| Drafts waiting for review | Never | Never |
| Approved summaries, notes and topic pages | Yes | Yes, unless hidden |
| Source cards | Yes | Only for Shared Intake |

**pkv note hide ID** hides a note from cloud models, together with every page built from it.
Claude Code's block on opening vault files directly stays, because those files contain archive links.
The MCP connection removes them.

## Checks

- Every paragraph cites numbered passages. The exact spans are saved in
  **private-data/operations/summaries**.
- A figure must occur in the cited passages. A decision needs the owner's explicit wording.
  A sentence that credits the owner with the AI's idea is replaced by a quote of the AI.
  Speculation that the source does not contain is removed.
- Figures the owner gave that the summary missed are quoted at the end.
- A topic page can link only to existing notes and cannot drop a source silently.
  Each earlier version is kept in **private-data/operations/history**. Owner notes at the
  bottom of a page survive updates.

## Limits

The checks cover English wording and catch common errors, not every misleading sentence.
Topic pages by an organizing AI are not checked paragraph by paragraph. A run is limited to five
conversations until the owner approves the full history.
