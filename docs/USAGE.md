# Using the vault

Every command, in detail. The [README](../README.md) explains what the project is.

The local archive profile inventories and preserves supplied exports, produces versioned conversation records and resolves exact source excerpts. It uses Python and local files, with zero inference calls or paid dependencies.

The project stays on the owner’s computer. Git provides local history for the source checkout. The private archive, Obsidian vault and search databases live outside Git. [Local-only deployment decision](adr/0003-local-only-deployment.md)

## Run from source on Windows

Run these commands in PowerShell from the checkout. Python 3.14.7 is the verified interpreter.

    $env:PYTHONPATH = "$PWD/src"
    python -S -m pkv doctor --json
    python -S -m pkv import probe tests/fixtures/chatgpt-branched.json --provider chatgpt --account fixture-1 --json
    python -S -m unittest discover -s tests -v

Use an owner-controlled directory outside the repository for private data. Supply the path with the global --root option or copy config.example.toml to config.local.toml and pass --config config.local.toml. Paths inside TOML resolve relative to that file. Initialization needs no model or editor.

    python -S -m pkv init --root ..\private-data

## Archive a scoped export

Use a pseudonymous account alias that stays the same for each provider and account. Put the export in the private inbox. Start with a read-only probe and review the count, detected format and any coverage gaps. Obtain explicit owner approval before processing a full history.

    $export = "..\private-data\inbox\approved-sample.json"
    python -S -m pkv import probe $export --provider claude --account claude-personal --json
    python -S -m pkv import add $export --provider claude --account claude-personal --json
    python -S -m pkv import status --json
    python -S -m pkv archive verify --json

The first ten source and revision references appear in the import summary. Use
**import status --batch BATCH_ID --details --json** for the private manifest and
**import status --source SOURCE_ID --json** for the latest observation. Use
**--details** on a probe to include private file and record locators. A probe
counts entries in recognized shapes. Import validates records and topology.

    python -S -m pkv source get SOURCE_ID --revision REVISION_ID --message MESSAGE_ID --part 0 --allow-source --json
    python -S -m pkv source render SOURCE_ID --revision REVISION_ID --output transcript.txt --allow-source --json

Excerpts accept **--start**, **--end** and **--max-chars**. Offsets are half-open Unicode character positions. Authorized transcripts are written under the private **operations/transcripts** directory.

Supported fixture formats include ChatGPT message mappings, Claude chat message
arrays, and generic JSON or JSONL objects with a **messages** array, plus UTF-8
Markdown, text and HTML for generic and DeepSeek fallback. HTML becomes inert
text. An optional UTF-8 **--metadata** file can carry **id**, **title**,
**created_at**, **updated_at** and **collection_method** for a manual document.
In a ZIP, place it at **DOCUMENT.pkv.json** beside the document. Provider
coverage refers to supplied material. Unknown formats and quarantined records
remain visible through the private archive reports.
An Anthropic manifest by itself reports its declared and listed file counts.
Supply the original export package or the companion JSON that contains conversation records to check transcript coverage.

## Add files through the intake folders

Drop a file into **Shared Intake** if a cloud AI may read it, or **Private
Intake** if only a local model may. Both are under **private-data/intake**.
Supported files are text, Markdown, HTML, JSON and ZIP conversation exports.
[Rules and limits](adr/0005-intake-zones-and-archive-access.md)

    $env:PYTHONPATH = "$PWD/src"
    .\.venv\pkv-mcp\Scripts\python.exe -B -m pkv intake status
    .\.venv\pkv-mcp\Scripts\python.exe -B -m pkv intake process --zone shared
    .\scripts\process-private-intake.ps1

The script starts the local model, processes Private Intake and stops the
model again. Each document becomes a cleaned summary in **private-data/operations/review**.

## Review summaries

Read and edit the draft files. The first line is the note's title. The code in
the file name approves or discards it, and several codes can go in one command.

    .\.venv\pkv-mcp\Scripts\python.exe -B -m pkv intake approve 1a2b3c 4d5e6f
    .\.venv\pkv-mcp\Scripts\python.exe -B -m pkv intake discard 1a2b3c

Approved notes can be read by cloud models. Add **--hide** to prevent that, or use
**note hide ID** later.

## Clean a private file with a local model

Drop a text, Word or PDF file into **Private Intake**. In LM Studio, turn on the **clean** server and ask the model to clean it. Read the page
it leaves in **Private Intake/To check**, then give the model the approval number written there. The original moves to the private archive and
the cleaned text to Shared Intake. [Design](adr/0009-cleaning-private-files-with-a-local-model.md)

    .\.venv\pkv-mcp\Scripts\python.exe -B -m pkv mcp config --audience local --clean

Register this server only where the model runs on this computer.

Your untouched originals are in **private-data/archive/Private files**, under their own names. To delete one for good, run this. Without **--yes**
it only looks.

    .\.venv\pkv-mcp\Scripts\python.exe -B -m pkv archive delete "File name.txt" --yes

## Drop files into Shared Intake

Put any file that an AI may read into **private-data/intake/Shared Intake**: notes, documents, chat exports, Google Takeout
files, pictures or books. Then sort them:

    .\.venv\pkv-mcp\Scripts\python.exe -B -m pkv intake sort

An AI connected with **--organize** can do the same with its **sort_shared_intake** tool, and then files what is waiting.
Long PDFs and EPUBs become searchable books. **books list** shows how well each was read, and **books rename** corrects a title.
[Design](adr/0007-shared-intake-notes-and-books.md)

## Open whole originals in the vault

**13-Archive** in the vault holds whole books and the cleaned text of everything shared. New files go there by themselves. This
command adds anything that is missing and links the notes to it. [Design](adr/0008-archive-inside-the-vault.md)

    .\.venv\pkv-mcp\Scripts\python.exe -B -m pkv vault archive

**share remove CODE** takes out a conversation you have no use for. An AI finds the code with **list_originals**.

## Color the graph in Obsidian

Close Obsidian completely, run this, and open it again. Your own color groups stay.

    .\.venv\pkv-mcp\Scripts\python.exe -B -m pkv vault colors

## Bring in Claude Code chats

This archives every chat Claude Code keeps on this computer. Add **--exclude** with the end of a folder name to leave one out.
Running it again adds only new or changed chats.

    .\.venv\pkv-mcp\Scripts\python.exe -B -m pkv import claude-code --account claude-code-1 --exclude AI-Projects-Index

**import codex** does the same for Codex. Then share the account with **--provider claude-code** or **--provider codex** as described next.

## Let any AI file conversations

This opens one account's archived conversations to cloud models, as cleaned copies that
the vault's tools show them. The originals stay in the archive.

    .\.venv\pkv-mcp\Scripts\python.exe -B -m pkv share create --provider claude --account ALIAS --allow-source

Then connect an AI as described below and ask it to file the shared conversations. It follows
[the filing guide](../src/pkv/filing-guide.md). **share list** shows progress, and **share finish**
removes the copies once you are happy with the result.

## Organize the vault with any AI

Register the vault with **--organize** and ask the AI to organize it. It reads a built-in
guide, then builds and links the topic pages. [Design](adr/0006-topic-pages.md)

    .\.venv\pkv-mcp\Scripts\python.exe -B -m pkv mcp config --organize

## Review extraction proposals

Read the report in **private-data/operations/reports**, then use its run ID. Only
accepted proposals enter the vault.

    .\.venv\pkv-mcp\Scripts\python.exe -B -m pkv extract review RUN_ID
    .\.venv\pkv-mcp\Scripts\python.exe -B -m pkv extract accept RUN_ID PROPOSAL_ID
    .\.venv\pkv-mcp\Scripts\python.exe -B -m pkv extract apply RUN_ID

## Use the local vault

Open the **vault** child of your private data directory as a folder in Obsidian,
then open **INDEX.md**. Follow **Sources → Claude** to browse the conversation
cards. Use Obsidian's Backlinks view to see which indexes link to a card.
Community plugins and a provider account are unnecessary.

The vault tools use the pin in the **vault** dependency group and work with the
verified local PyYAML 6.0.5 installation. Use regular Python for these commands
so it can load the installed package.

    $env:PYTHONPATH = "$PWD/src"
    python -m pkv reindex --source-provider claude --source-account claude-personal-1 --json
    python -m pkv search "your keywords" --scope source --limit 10 --json
    python -m pkv search "a conversation title" --json
    python -m pkv get SOURCE_ID --json
    python -m pkv validate --owner-source --json

Search uses FTS5 with literal terms. Ordinary search covers approved manual
notes and source cards. **--scope source** searches the separate owner index
of conversation text and returns short matches with the revision, message ID,
part and offset. Use **source get** for an exact span. Keep both SQLite databases
inside the private **operations** directory.

To register an owner-written note, put a Markdown draft directly in **vault/11-Inbox**
and run **note add** explicitly. The draft stays in the inbox. Edit the
registered Markdown note in Obsidian and reindex after making changes. For a
generated source card, add edits under **Owner notes**. **--sensitivity restricted**
keeps a manual note out of the generated navigation and ordinary search.

    python -m pkv note add --file "..\private-data\vault\11-Inbox\draft.md" --type idea --title "My idea"
    python -m pkv reindex --source-provider claude --source-account claude-personal-1 --json

## Use the read-only local MCP server

The optional Windows environment uses the official Python MCP SDK 2.4.0. Its
dependency versions and hashes are in [requirements-mcp.lock](../requirements-mcp.lock).
The approved setup downloaded these packages once. The installed server uses
local stdio and can start without network access. [Official MCP Python SDK](https://pypi.org/project/mcp/2.4.0/)

From the checkout, print the registration JSON for a compatible local MCP host.
The command uses the current interpreter and configured private root.

    $env:PYTHONPATH = "$PWD/src"
    .\.venv\pkv-mcp\Scripts\python.exe -B -m pkv mcp config --audience local

Use **--audience local** only when the client and its model both run on this
computer. The default is **cloud**, which leaves out hidden notes and source cards.

Use **get_index** and **get_status** to orient a client, **search_knowledge**
to find approved notes and source cards, and **get_document** for bounded
retrieval by stable ID. Use the separately scoped CLI for conversation text
search and exact source excerpts. Register the server with an offline host and
model runtime so that tool responses stay on this computer.

To search through MCP directly from the terminal, run the local stdio client.
It starts the server for one request and returns results without loading an
inference model.

    .\.venv\pkv-mcp\Scripts\python.exe -B -m pkv mcp search "Claude" --type source --json

LM Studio can register the same configuration as a local server in its
**mcp.json** settings. For the documented local chat integration, choose an
installed model and the **personal-knowledge-vault** server. The terminal client
works independently of LM Studio's HTTP server or model runtime. [LM Studio MCP host configuration](https://lmstudio.ai/docs/app/mcp)

To recreate the environment from locally cached wheels, use the pinned
interpreter and sync the hash-locked dependencies offline.

    uv venv --python (Get-Command python).Source --no-python-downloads .venv/pkv-mcp
    uv pip sync --offline --require-hashes --python .venv/pkv-mcp/Scripts/python.exe requirements-mcp.lock

## Preview a local extraction pilot

The pilot uses validated primary spans from a bounded source sample. Start by
previewing the scope. The default selection takes a short and a longer
conversation based on archived message counts.

    .\.venv\pkv-mcp\Scripts\python.exe -B -m pkv extract plan --provider claude --account claude-personal-1 --max-sources 2 --max-chunks 4 --json

For inference, point the pilot at the installed model exposed by an
OpenAI-compatible runtime bound to 127.0.0.1. Use its loaded model alias and the
exact GGUF path. LM Studio can enforce the result format with a JSON Schema.
[LM Studio structured output](https://lmstudio.ai/docs/developer/openai-compat/structured-output)

    .\.venv\pkv-mcp\Scripts\python.exe -B -m pkv extract run --local --provider claude --account claude-personal-1 --max-sources 2 --max-chunks 4 --port 1234 --model LOCAL_ALIAS --model-file PATH_TO_GGUF --json

Use **--source** for a specific approved source ID and **--max-input-tokens**,
**--max-output-tokens** and **--max-runtime** to bound the run. Review the
Markdown report in the private **operations/reports** folder. The adjacent JSON
contains exact revision and evidence spans. The pilot makes proposals for
review and leaves canonical Markdown and the archive unchanged.

| Exit code | Meaning |
|---|---|
| 0 | Operation succeeded. Check parse state and coverage for partial batches. |
| 2 | Invalid or over-limit input. |
| 3 | Missing source or unsupported input format. |
| 4 | Permission, conflict or archive integrity error. |
| 5 | Local runtime failure. |

See the [design decisions](adr) and the [threat model](THREAT-MODEL.md).
