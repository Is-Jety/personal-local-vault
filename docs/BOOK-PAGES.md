# How to write a book page

For any AI that writes the vault page of one of the owner's books. The **Books** part of the filing guide has the rules for what a page
says. This is the order of work. Follow both.

## Reaching the vault

Use only the vault's tools. Do not open, list or change files in **private-data** yourself, and do not write your own scripts against it.
If your app is not connected to the vault, this command calls the same tools from the project folder:

    .\.venv\pkv-mcp\Scripts\python.exe -B scripts\vault_tool.py read_book book=b001 page=1

Without a tool name it lists them all. A value that starts with @ is read from a file, such as
**body=@.work\page.md**. PowerShell drops the quotes in a list, so put the sources of a topic in a file such as **sources=@.work\sources.json**. Keep drafts in **.work**, which Git ignores.
Your app may ask the owner for access to **private-data**, which sits beside the project. Ask for it instead of working around it.

## Steps

1. **get_organizing_guide.** Read the Books part.
2. **list_books.** Work only on the books the owner gave you. If yours already has a page_id, stop and say so.
3. **read_note** with the page_id of a book page the owner already likes, if there is one. Match its shape, tone and depth.
4. **get_book_contents**, then **read_book** from page 1. Each call returns several pages. Continue from next_page. Take notes with the page
   number beside each one. Read the whole book if it is under about 150,000 words. For a longer one, follow the guide and say on the page
   which chapters you read only in part.
5. **list_topics**, then **read_topic** for the one or two topics the book could really help. Use only what those pages say about the
   owner. Do not guess at their plans.
6. **Write the draft** to **.work**: an opening on what the book is, who wrote it and for whom; how it works as a whole; a section for each
   part or chapter with its pages; and last, what the owner could use it for. Aim for 12,000 to 20,000 characters.
7. **Check it before saving.** The checks below are part of the work.
8. **save_book_page**. Then add two to five figures with **add_book_figure**, after looking at each with **view_book_page**.
9. **Point the topics at the page.** A topic may link to the whole book by its code, such as (b001). Read that topic again, change that link
   to the new page's ID, and save it with **save_topic**, keeping its category, all its sources and the rest of its text. If the topic does not mention the
   book yet and the book helps it, add one sentence that says how.
10. **Report** to the owner: what you read in full and in part, which claims you checked, what you corrected and what you are unsure of.

## Checks

These are the mistakes earlier pages had.

- **Every number:** find it on the page you cite. Read that page again, not your notes.
- **Every page number:** it must be the file page that read_book shows, and the page where the fact is, not one nearby.
- **Fifteen claims picked across the whole page:** compare each with the book's own words. If one is wrong, check that whole section again.
- **Joined facts:** two true facts in one sentence must not suggest a link the book does not make.
- **Strength:** "may", "can" and "on some engines" must stay in. Do not turn them into "always".
- **Charts, tables and equations:** look at them with **view_book_page**. Leave out what you cannot read with certainty.
- **Your own words:** no sentence copied from the book.
- **The last section:** do not stretch the book to fit the owner's projects. If it does not help one, leave that out.

## Working beside other AIs

Several can work at once if each has its own book. Saving waits its turn. If a topic has changed since you read it, read it again and
make your small change to the new version. Never undo another AI's text. Do not change code or documents in this project, and do not commit.
