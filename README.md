# Personal Local Vault

A private vault for everything you know, kept on your own computer.

Drop in your notes, documents, books and AI chats. The vault turns them into linked Markdown pages you can browse in
[Obsidian](https://obsidian.md), and any AI you choose can search it to help you. There is no account, no server to rent and no cloud copy.

What makes it different is that it treats **local AI** and **online AI** as two different kinds of guest. Each one gets its own connection, with its
own tools:

- An **online AI** (Claude, ChatGPT, DeepSeek and so on) can read the vault, and can file new things in it if you allow that. It has no tool for your
  private files.
- A **local AI**, running on your own computer, can clean a private file. It finds the names, addresses and other details, and you check the result
  before anything else sees it.

## How information flows

```text
                                    YOU
                                     |
              +----------------------+----------------------+
              | fine for any AI                             | private
              v                                             v
    +-------------------+                         +--------------------+
    |   SHARED INTAKE   |                         |   PRIVATE INTAKE   |
    +-------------------+                         +--------------------+
              |      ^                                      |
              |      |                                      v
              |      |                            +--------------------+
              |      |                            |  "clean" MCP       |
              |      |                            |  LOCAL AI ONLY     |
              |      |                            |  finds private     |
              |      |                            |  details           |
              |      |                            +--------------------+
              |      |                                      |
              |      |                                      v
              |      |                            +--------------------+
              |      |    cleaned copy            |  YOU CHECK IT      |
              |      +----------------------------|  and give the      |
              |                                   |  approval number   |
              |                                   +--------------------+
              |                                             |
              v                                             | untouched original
    +-------------------+    exact original                 v
    |   SORTING         |------------------------>+--------------------+
    |   fixed rules,    |                         |  PRIVATE ARCHIVE   |
    |   no AI           |                         |  outside the vault |
    +-------------------+                         |  no AI has a tool  |
              |                                   |  that opens it     |
              | books, and cleaned text           +--------------------+
              v
    +--------------------------------------------------------------+
    |                          THE VAULT                           |
    |                                                              |
    |   Archive ------> Summaries ------> Topics <-----> Ideas,    |
    |   whole books,    one for each      one for each   decisions,|
    |   cleaned chats   chat or file      subject        questions |
    +--------------------------------------------------------------+
         ^                         ^                         ^
         | browse and edit         | read, or read and       | read
         |                         | write (you choose)      |
         |                         |                         |
    +----------+          +------------------+      +------------------+
    | OBSIDIAN |          |  vault MCP       |      |  vault MCP       |
    |   you    |          |  for ONLINE AI   |      |  for LOCAL AI    |
    +----------+          +------------------+      +------------------+
                                   |                         |
                          Claude, ChatGPT,           models in LM Studio
                          DeepSeek ...               on your computer
```

## The connections

All of them are [MCP](https://modelcontextprotocol.io) servers that run on your computer. An app starts one when it needs it.

| Connection | For | What it can do |
|---|---|---|
| Vault | Any AI | Search and read notes. It cannot change anything. |
| Vault with **--organize** | An AI you trust to file things | Also sort Shared Intake, read whole books and write linked notes. Old versions are kept. |
| **clean** | Local AI only | List, read and clean files in Private Intake, and nothing else |

The clean server refuses to start in online mode. Its tools never appear in the other connections.

## Cleaning a private file

1. Drop the file into **Private Intake**.
2. Ask your local AI to clean it. Fixed rules have already hidden emails, phone numbers, passwords and keys before it reads a word.
3. The AI names the details that are left, and the program takes them out. The AI cannot rewrite your text.
4. You read the cleaned page. It has an approval number that the AI is never shown.
5. You give the AI that number. The original moves to the private archive under its own name, and the cleaned copy goes to Shared Intake.

## What it does not protect against

- **Whatever an online AI reads leaves your computer.** It goes to the company that runs the model. Put only what you accept that for in Shared
  Intake, or hide a note from online AI with **note hide**.
- **An AI agent that can open files on your computer does not need these tools.** Use the agent's own settings to block the private folders.
- **The program cannot tell whether a model is really local.** Add the clean server only to an app that runs models on your computer.
- **Cleaning can miss something.** That is why your own check is a required step.
- **Nothing is encrypted.** Anyone who can use your account on this computer can read the files.

## Set it up

You need Windows and [uv](https://docs.astral.sh/uv/). It was built and tested on Windows 11 with Python 3.14.7. In PowerShell, from this folder:

    uv venv --python 3.14 .venv/pkv-mcp
    uv pip sync --require-hashes --python .venv/pkv-mcp/Scripts/python.exe requirements-mcp.lock
    $env:PYTHONPATH = "$PWD/src"
    .\.venv\pkv-mcp\Scripts\python.exe -m pkv --root ..\private-data init

Your data goes in **private-data**, beside this folder and never inside it. Open **private-data/vault** in Obsidian.

These print the settings to paste into an AI app: read-only, with writing, and cleaning for a local AI.

    .\.venv\pkv-mcp\Scripts\python.exe -m pkv --root ..\private-data mcp config
    .\.venv\pkv-mcp\Scripts\python.exe -m pkv --root ..\private-data mcp config --organize
    .\.venv\pkv-mcp\Scripts\python.exe -m pkv --root ..\private-data mcp config --audience local --clean

Then drop a file into **Shared Intake** and tell your AI: *"Read the organizing guide, sort my Shared Intake and file what's new."*

[Every command](docs/USAGE.md) · [Design decisions](docs/adr) · [Threat model](docs/THREAT-MODEL.md)

## Use it on another computer

This repository holds only the program. Your **private-data** folder never goes to GitHub, so a new computer starts with an empty vault. To
bring your vault along, copy **private-data** yourself, for example on a USB drive.

## License

[Apache 2.0](LICENSE). This is a personal project, made for one person on one computer. You are welcome to use it, but it comes with no support
and no warranty.
