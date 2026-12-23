# 0009. Cleaning private files with a local model

The owner asked for this on 2026-12-23. It adds a second way through Private Intake. The older one, a cleaned summary written by
**process-private-intake.ps1**, still works.

## Flow

1. The owner drops a text, Word or PDF file into **Private Intake**.
2. A model in LM Studio reads it through the **clean** server. The fixed rules in **redact.py** have already run, so passwords, keys and
   emails never reach the chat.
3. The model names the private details that are left. The code takes them out everywhere, so the model cannot change other words.
   A part of a removed name that still stands alone, such as a first name, is pointed out to the model and on the page.
4. The cleaned page waits in **Private Intake/To check** with an approval number. The owner reads it and may edit it.
5. The owner gives the model the number. The original goes to the private archive, which is checked before the intake copy is removed,
   and the cleaned text goes to **Shared Intake**. Any AI with the writing tools can then file it.

## Rules

- **Separate servers.** The private tools exist only in a server started with **--audience local --clean**, which has nothing else. The
  server for cloud models never lists them, and **--clean** refuses to start without **--audience local**.
- **The owner approves.** No tool returns the approval number. It changes each time the page is cleaned, and three wrong numbers lock the page.
- The state in **operations/cleaning** holds source IDs and counts, never the details that were removed.

- **Original names.** The untouched original also goes to **archive/Private files** under its own name, for the owner. The vault's card still links
  to a copy with a random name, because an AI may read the vault and a file name can give something away.
- **Deleting.** **pkv archive delete "NAME"** finds one private original by its file name, and with **--yes** deletes it with its copies, card and
  records. It refuses if a note is built on it.

## Limits

- The server cannot tell whether its client's model really runs on this computer. Register **clean** only in LM Studio.
- An agent that can open files or run commands on this computer could reach Private Intake without these tools. Leaving a tool out does not
  prevent that. The folder's **AGENTS.md** tells it not to.
- A model can miss a detail, so the owner's check matters. Pictures, scans without readable text and chat exports are not supported.
