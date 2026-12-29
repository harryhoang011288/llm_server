# Changelog

## Unreleased

- SQL mode checks for a fresh query before answering and can show totals, row counts and requested workbooks directly. A follow-up such as “What about October?” can reuse a recent monthly filter and run it again. Invalid filters and conflicting aggregates raise errors. Excel exports respect the requested row limit.

- See the specific problem above an answer that needs review. Open **Show checks** for the step count and remaining notes.
- Read and edit long step labels on a phone, keep the approval button in view and confirm before discarding edits. Paused plans offer a way to turn planning back on before you resume.
- Answer plan now marks finished steps with a gray check, the current step with a rotating ring and upcoming steps with dashed circles. The ring stays still when you prefer reduced motion. Collapsing the plan keeps the active step, progress count and **Pause plan** in view.
- Removed Specialist mode and its extra analysis call. **Reply details** still shows plan steps, sources and answer checks. Older clients can still send `plan_specialists`, which the server ignores.
- Read full sheet titles and starter prompts with larger text on small phones. Keyboard focus and selected sources are easier to see in both themes.
- Search Settings by feature, including OCR, Voice and Brave, and return to the same results with Back.
- See the selected document collections or SQL-only mode before sending. The assistant picker and Send stay within reach on small phones.
- **Reply details** collects completed plans, token counts, context and timing below each answer. The header shows the ready model and warns when context is over 80% full.
- Find tools by name or ID in **Settings → Tools and web search**, browse by task and tap a name for details. If search settings fail to load, you can retry and still manage tools.
- Web search uses DuckDuckGo, or Brave with a key, as in the last release. The web index of your own that recent test builds offered is gone. If you had started one, its files are deleted when the server starts, and searches use DuckDuckGo again even if **Ask DuckDuckGo** was off.
- Read websites that put their whole page into a form, as those made with ASP.NET do. A web search got no text from them. Among them are tradingeconomics.com, qdnd.vn and vanban.chinhphu.vn.
- See how often DuckDuckGo turns your server away, under **Settings → Tools and web search → Web search**. It takes some servers for a program and gives them nothing. The self-check warns when that is half of the searches, and an answer says so when one of its two searches is missing. A Brave key helps.
- Lose no request when an update takes over at the very moment in which an app sends its next one on an open connection. It could end with “connection reset”.
- Read PDFs in a web search, and pages whose text only JavaScript shows, as far as they carry it as data.
- Find answers in other words, or in another language, on the pages of a web search. The model used to get the start of three pages. Now the server reads all pages found and picks the pieces that say most about the question, by their words and, with the embedding model of the knowledge base, by their meaning. Tables keep their rows, and a list that you ask for isn't cut up.
- Look up facts on the web instead of answering from the model's memory: “Who painted the Mona Lisa?”, “dân số Đà Nẵng”, “minimum wage 2026”. With web search on, the server searches such a question itself, before the model writes.
- Search the web for “google translate” when somebody asks for it, instead of “translate”.
- Show no source numbers that don't exist. A small model wrote “[1]” behind facts that it hadn't looked up.
- Find Settings by task under Chat, Tools and data, Server, and Activity and support. Empty groups and unavailable voice and image controls stay hidden.
- **Apps and devices** brings together network sharing, the phone QR code, app addresses and API keys. Settings checks Tailscale only when you open this panel.
- **General** now holds Voice, local OCR for attachments and keyboard shortcuts. Expand **Other shortcuts** to see the fixed keys.
- **Tools and web search** shows the search provider and manages the Brave key. The optional browser key moved to **Account → Advanced**, where you can replace it or clear it even if it has expired.

- Name the best product, customer or month by its total, in SQL Server tables and in Excel and CSV files. “Which product sold the most?” came back with the one with the largest single line, and the weakest month was often the newest one.
- Leave paid and cancelled bills out of what is overdue or owed, and count an order once when a question goes through its lines. Revenue of a month could come out several times too large.
- Keep two customers with the same name apart in a ranking of SQL Server tables. They were added together.
- Read the conditions of a pasted SQL query: `N'Đã thanh toán'`, `[Total]`, `NOT`, `BETWEEN`, `LIKE`, `OR` between two values, `YEAR(…)`, `GETDATE()` and short names such as `c.Name`. `N'…'` found no row at all, and `NOT Status = 'Paid'` found the paid ones.
- Compare quarters without a wrong period: a filter with the months of another quarter is put right, and the answer says so.
- Wait up to seven seconds for a SQL Server Express whose database is asleep. A question gave up after one second with “The company database can't be asked right now”, and **Connect** and **Save** in Settings at once.
- Say that a column such as 2026 or “Order ID” is missing. The answer came from the closest name, 2025 or “Order date”.
- Tell “chưa” (not yet) from “chứa” (contains) in filters of Excel files. “Lọc các đơn chưa thanh toán” could keep the paid ones as well.
- Do what “Drop the rows where …”, “Remove the cancelled orders” and “Export the 5 largest orders” ask, with the rows of the attached file. The first was read as “never mind”, and for the others the model typed the table again. A request with two parts, such as “filter … and remove …”, asks which rows to keep when only one of them is clear.
- Filter Excel and CSV files by a value of several words, such as “Thành phố là Hà Nội” or “Status is On hold”. These requests were refused with “Please quote the complete filter value”.
- Work on requests about cancelled, unpaid or undelivered rows, such as “Lọc các đơn đã hủy”, “các đơn chưa được giao” and “the customers who did not pay”. These words were taken for “never mind”, and the file was left alone.
- Save the right rows at once for requests like “Export the unpaid orders from Huế”, without the model. It could take minutes to type the table again, keep just the rows that should go, or use one of two conditions.
- Keep both conditions of a request like “Filter the paid orders over 5000”. The file had the unpaid ones over 5000 as well, like the file for “Export the paid orders sorted by amount”. For a chart or a PDF of some rows, the server asks you to save those rows first.
- Tell “or” from “and” between conditions, as in “the unpaid orders or the ones over 5 million”.
- Read “5 triệu”, “500k” and “5 million” in filters of Excel and CSV files. The request came back with “Write the amount with all its digits”.
- Save the right rows for “the unpaid orders of An” when a customer's name is also an ordinary word. The name was taken for “an”, and the file had everybody's unpaid orders. “An” also finds Trần Văn An and Nguyễn Văn An, and the message with the file names them.
- Take amounts between two values, dates, “except”, an order and the largest or newest rows in requests such as “Export the unpaid orders from Huế or Hà Nội between 2 and 5 million since June, sorted by Amount”. Many of them ended without a file.
- Understand these requests in Vietnamese typed without accents, such as “loc cac don chua thanh toan tren 5 trieu ra excel”.
- Ask which column is meant by “customers with more than 3 orders” or “đơn trên 30 ngày”. The file could have every row with an amount over 3.
- Remove pages from a PDF. “Xóa trang 3” saved a new file with page 3 alone, and “Remove page 3” ended in “List only the pages to export”. “Delete the last page” and “all pages except page 3” work, too.
- Move pages to the front or the end of a PDF: “Put the last page first” saved the last page alone.
- Leave out what a request leaves out: “Summarize all slides except slide 2” was answered with slide 2 alone, and “Skip page 1 and summarize the rest” with page 1.
- Rotate pages where they are: “Xoay trang 1 sang phải” keeps the other pages. The new file had the rotated page alone, or there was none.
- Add a text at the end of a Word document. For “Thêm vào cuối hợp đồng câu: …” a comment was put on the first paragraph.
- Delete slides from a PowerPoint file. The answer was “Supply a title, body or destination”.
- Change one cell that a request names by its row, such as “Đổi trạng thái đơn D003 thành Đã hủy” or “Mark 1003 as paid”. The answer was “Please specify one destination cell and its value”.
- Add a column with a part of another one, such as “Thêm cột VAT bằng 10% của Số tiền”, or an empty one, such as “Thêm cột Ghi chú”.
- Delete columns of a workbook, or all but the named ones: “Xóa cột Ngày”, “Keep only the Code and Amount columns”. The Office steps could only hide columns, and for “Xóa cột Ngày” a small model hid all the others.
- Rename a column. “Đổi tên cột Mã thành Mã đơn” renamed the sheet.
- Read amounts in words: “under a million”, “dưới nửa triệu”. “Export orders with an amount under a million that were paid” saved every paid order.
- Keep both conditions of “Lọc mấy đơn của chị Giang trong tháng 6”, and read “khách còn nợ”, “chưa trả tiền” and “customers who still owe us” as the unpaid ones. The file could have the orders of other months.
- Hide the phone numbers or email addresses of a PDF without naming each. The server looked for the words “phone number” in the file.
- Find the partner of a row in another table, or an invoice in a list of payments, when its name or number has other capitals or spaces there, as Excel does.
- Hide all of a text in a redacted PDF. A number or a word that a hyphen divides at the end of a line stayed readable, and so did names whose accents are characters of their own.
- Read files that hold Vietnamese as letters with separate accents (“Unicode tổ hợp”), and file names from a Mac. They look like any other, but no column, value, word or name was found: “no column 'Trạng thái'; columns are: Mã, Trạng thái”.
- Add up a name under one spelling. “Hà Nội” and “hà nội” were two cities, so the wrong one could come out on top. Rows without a name are a group of their own, and no longer stop an Office step.
- Read lists of names with a comma in them, such as `Customer in ('Lê, An', 'Hà, Bình')`. The table tool added up the orders of An, and looked for dates and amounts such as `'1,000'` in vain.
- Show Vietnamese in filled PDF forms. “Nguyễn Văn Ấn” was printed as “Nguy?n V?n ?n”.
- Read the charts and SmartArt of a PowerPoint file. “What was the revenue in Q2?” found nothing on a slide with a chart.
- Draw charts with amounts of a billion or more and with long names of companies. The answer was “Use smaller units or fewer decimal places” or “Use shorter chart labels”.
- Find the table in a PDF when the request doesn't name its page. Only the first page was read.
- Split a PDF into all its pages with “Tách từng trang thành file riêng”, and save a single page, or “only pages 2 and 4”, as one PDF instead of a ZIP.
- Say which page of a scan was read, and how to get the next one. Asked for the text of a scan, the answer had the first page and said nothing about the others.
- Sign in with a name or a password that has Vietnamese letters from every keyboard. The one of Windows types an accent as a character of its own, so a password from a phone was wrong there, and a new account with such a name was refused. “đạt” is now also “Đạt”.
- Say what is wrong when a step can't write into merged cells, save a scan as text, or show Vietnamese letters because the Linux server has no font with them.
- Hand a request such as “Give me a file with the 5 lowest prices” to the chat. The answer was “Specify the exact Excel action and target”.
- Answer “So sánh doanh thu quý 2 và quý 3” when the model writes the quarter in the wrong field, or makes the same mistake for both. The reply was “I wanted to use another tool, but this reply can't make more calls”.
- Finish a comparison after one failed question to the tables. One try was left after an error, so the figure of the second quarter was missing.
- Answer everybody who connects in the moment before an update takes over. A request that was still on its way got cut off.
- Keep the **SQL** button on while the server starts again after an update.
- Count the tokens of numbers. For the model each digit is a token, so a price list or a bank statement has about four times as many as the server thought, and the reply failed with a message from the engine. The page now shows the real size, takes the first part of a file that is too long, and also reads such documents in the knowledge base.
- Limit the first rows that the model gets of a wide spreadsheet. Fifty rows with 40 amounts each filled the whole context.
- Say it in words when a chat is too long: “This is too long for the model: 21,300 tokens, and it can read 16,384 at once.” Apps get the code `context_length_exceeded`, with which many of them shorten the chat by themselves.
- Shorten long results of tools when the model has no room for them, instead of failing. The start and the end stay.
- Count a member's daily tokens as tokens. The server checked the limit with the bytes of the text, so a long question in Vietnamese was refused although only a fraction of the allowance was used.
- Read Word files as people see them. Tables stand where they belong in the text and not all at the end, a merged cell comes once, and the numbers that Word adds by itself are there. “What does Điều 5 say?” found nothing in a contract with automatic numbers. Form fields, text boxes and tracked insertions were left out, so “Trả tiền trong 45 ngày” read “Trả tiền trong ngày”. This also holds for the knowledge base, which reads its documents once more after the update, and for the Office steps.
- Read Vietnamese text and CSV files that Windows programs save as “ANSI”. “Số lượng” came out as “Sôì lýõòng”. One broken letter no longer garbles a whole UTF-8 file.
- Say it when a PDF, Word, Excel or PowerPoint file has a password or the format of an old Office version. The message was “File is not a zip file”.
- Save chats while a backup runs. The backup copied the accounts database in one go and kept everybody waiting, and after 5 seconds a chat was not saved. A change to an account that failed at such a moment also kept the database locked until the next successful one.
- Make the backup when a file has a date before 1980, such as a plugin copied from a disk without a clock. Every backup failed with “ZIP does not support timestamps before 1980”.
- Search a document by its meaning as soon as the embedding model is back. One that was added while the model was away was found by its keywords only until the next start of the server.
- Save all changes to a member or none. With a new password that was too short, the page showed an error, but the other changes were saved.
- Search the web for the whole subject. “Google CEO” was sent as “CEO”, and “search engine market share” as “engine market share”. A Vietnamese search for something recent gets its month in Vietnamese.
- Ask what is meant by `1250000 + 10%` in the **calculator**: a phone gives 10% more, a spreadsheet adds 0.1. It added 0.1, so a price with VAT was wrong.
- Answer Ollama apps that send a chat without messages to load the model in advance, as Ollama does. They got an error.
- Leave other files in the backup folder alone. Every install and update gave them a new owner (Linux) or new permissions (Windows). A backup folder next to the data folder with a name that starts the same, such as `C:\LLMData-backups`, got no permissions for the server at all.
- Set up **phone access** on Windows. It stopped with “The password was not set” or “'tailscale serve' failed” although both had worked, and Tailscale's link for turning on HTTPS wasn't shown.
- Keep the tray icon running when the disk is full. It stopped because it couldn't write its log.
- Go on with a chat on another device while it is still open on the first one. The older page answered with “Could not save this chat”, and what was written there got lost. It now takes over the new messages, also when you come back to it.
- Get a message back in the message box when you were signed out while typing, and send a message again whose saving failed.
- Paste cells from Excel as text. The page took the picture that Excel puts beside them.
- Use the microphone in Chrome on Android. Words came twice and more: “doanh thu doanh thu tháng”.
- Make Word, Excel and PowerPoint files that look like the reply (**make_file**). Lines of an address or a signature were joined to one long line, `<br>`, `***`, `\*` and `_` stayed as signs, `____` for a signature disappeared, lists lost their third level, and a letter got two titles.
- Keep `$`, `€` and `₫` in Excel files made from a reply. The amounts lost their currency.
- Fit the text of a slide into its box. Long lists and tables ran over the slide's edge.
- Add up all rows of a new Excel table that has no headers. The first row was taken for headers, so the total was too small.
- Show headings, lists, tables and bold text in Word reports made by the Office steps. They showed the signs of the Markdown text, such as `**` and `|`. An exact text that you give stays as it is.
- Fill Word templates, merge letters and replace words in the whole file. Headers, footers and text boxes were left out, and a paragraph with a link or a picture stopped the step. The answer now names all fields that have no value.
- Make a deck with the number of slides that you ask for, also when one topic is long. One slide more made the whole step fail.
- Write a long Word, Excel or PowerPoint file once more with twice the room when it reaches the limit for one reply, and say so if it is still too long. It was written up to three times and then failed with “expected valid JSON”. **Resume plan** and **Continue** start such a file again with more room.
- Translate whole Word and PowerPoint files, up to 40,000 characters with headers, footers, links and dotted lines to fill in. The limit was 3,000 characters without links, and one changed number stopped the whole file. Such a line now stays as it was, and the answer names it.
- Keep the days of the week in a translation. “Thứ 2” became Tuesday instead of Monday, and nothing noticed it. The model now learns what the weekdays in a text mean, and a wrong one is written again.
- Let the model answer questions about a whole contract, email thread or meeting note. “Check this contract for risks” or “List the action items” listed the lines with certain keywords and missed the rest. Requests for a file, such as “Extract action items to Excel”, still make one, and the model writes it itself if no line looks like a task.
- Make minutes, task lists, timelines, payment checks and briefings from Vietnamese files too. A plan with “Công việc, Bắt đầu, Kết thúc” and a payment table with “Tổng tiền (VNĐ)” were refused, and “Thống nhất ngân sách” or “Minh phụ trách khách hàng” counted as talk instead of a decision and a task. Vietnamese notes now get Vietnamese headings.
- Answer ordinary questions about a spreadsheet. “Tổng doanh thu trong file này là bao nhiêu?” and “What is the average unit price?” ended with “Office operation failed. Choose an exact column from …”, because only a part of the column's name was read. “Tổng Net của Hà Nội” gave the total of all rows. A question with a condition now goes to the model, and so does one that isn't about the file, such as “Tổng thống Mỹ hiện nay là ai?”.
- Show the lowest and highest value of a range, a what-if calculation and the check of a formula as a list. They came as raw JSON.
- Find the table below a title in the chat too (**analyze_table**). In a report with a title right above the table it answered “no numbers in that column”, and it refused a table with a blank row above its total. Two different tables in one CSV file were added together. Now the first one counts, and the answer says so.
- Answer “Tổng doanh thu theo chi nhánh” with the sum of each branch. A small model asks the tool for a total “by” a column, got one sum of all rows and added up the branches in its head.

## [1.1.0](https://github.com/harryhoang011288/llm_server/releases/tag/v1.1.0) — 2026-12-26

**[Back up before upgrading from v1.0.0](INSTALL.md#updates-and-recovery).** This release uses data format 2. Restoring an older application alone cannot undo the chat conversion.

- Share web chat over a trusted home network from **Settings → Connect an app**. The switch updates the desktop listener without reloading the model. LAN access uses HTTP and may need a Windows Firewall rule.
- Share web chat over private HTTPS using **Allow Tailscale access** under **Phone access** or **Connect an app**. Scan the QR code on another device in your tailnet. LAN access can stay off.
- Only an administrator on the server PC can change sharing. Set an admin password before enabling either switch. The Tailscale switch leaves existing custom routes and public Funnel settings alone.

- A busy server now has 96 waiting places by default. One application can queue up to 49 requests while leaving room for others. Existing explicit queue limits and the 256 MiB waiting budget stay in effect.

- Busy servers can defer a planned upgrade without interrupting replies. The installer keeps the API and proxy ports open, checks the replacement model with a short reply and releases queued calls gradually. The first update from an older server requires a quiet maintenance window.
- Linux setup checks Python and listener conflicts before downloading. Updates preserve custom proxy ports. Keeping data during Linux uninstall now protects nested data and backups.

- Edit workbooks as Excel saves them. The Office steps refused almost every file from today's Excel or LibreOffice, because of parts that these programs add to each file. What an edited copy would really lose, such as links or sparklines, is now named.
- Count nothing twice in a table with a total row. “Tổng doanh thu” over a sheet that ends with “Tổng cộng” came out twice as large in the Office steps, and **analyze_table** refused such a sheet. The answer says which row was left out.
- Read reports with a title above the table, a total and a signature below it, and columns with formulas. These steps stopped with “First row must contain unique, nonblank headers” or “Formula or error cells found”. They use the results that Excel saved in the file.
- Keep real dates, amounts like `25.000 ₫` and percentages as such in filtered and grouped files. Dates became text like “2026-02-03 00:00:00”.
- Put a new row above the total and read its values like their columns. “Thêm dòng Thước, 10, 25.000” wrote 25 below the total. Sums include the new row.
- Give the total row of a new Excel file real sums. The model adds up in its head and was often wrong, and a second total could count the first one too.
- Sort names in Vietnamese order (An, Ánh, Âu, Bình, Dũng, Đức). Đức and Ánh came after Vinh.
- Find “hà nội” when a filter says “Hà Nội”, 25000 when it says “25.000”, and compare a column that has some empty cells or “N/A” in it.
- Change only the formulas of the sheet itself when a sheet is renamed. Renaming Sales also broke formulas that use a sheet called NetSales.
- Keep the results of formulas in the file after a change of its looks, so that a phone or a mail preview still shows them.
- Answer questions from the live tables of a Microsoft SQL Server, in English and Vietnamese, and save the rows as an Excel file. An admin connects it in **Settings > SQL Server** and picks the tables. It only reads: the model can't write SQL, and a login that can change data is refused. Members can ask once you allow it for each of them.
- Give better answers from SQL Server tables with a small model such as the 4B. It now knows the values of a column like Status, names people and products instead of their numbers, understands a quarter (2026-Q2, quý 2/2026), shows the newest rows first, and can leave parts of its question out. A Vietnamese question gets amounts written like 344.568.000.
- Answer only from the SQL Server tables with the new **SQL** button in the message box: no web search, documents or files. Each reply can show the SQL query that ran.
- Find “Cần Thơ” in a SQL Server table when the model looks for “Can Tho”, and leave paid bills out when somebody asks what is overdue.
- Try a connection to the SQL Server once more when it breaks off. SQL Server Express closes a database that nobody uses.
- Keep the names of people and companies in the SQL Server tables, such as an employee's, out of web searches, unless somebody asks for one.
- End no reply without a word after a tool brought a result. The model is asked once more for the answer.
- Recognize more conversational Office requests in English and Vietnamese. Keep named files, row conditions, cell ranges, slide destinations and ordered PDF pages with the requested action. Ask for clarification when a calculation would drop a condition.
- Preview filtered spreadsheet rows, calculate grouped projections and match unambiguous English and Vietnamese headers in read-only answers. Conflicting tool arguments are rejected before saving.
- Add Excel dropdowns and live row highlights, check or clean selected fields, stack up to 20 tables and preserve supported charts and tables on compatible edits.
- Edit simple Word headers, footers and table cells, move PowerPoint slides, insert editable charts and export ordered PDF pages. An optional isolated Linux renderer handles print layouts.
- Read PNG and JPEG invoices with local OCR, recognize Vietnamese task assignments and reconcile explicitly identified split payments.
- Keep the right rows for every way to say a condition, in English and Vietnamese. “Qty not more than 5” and “Qty không nhỏ hơn 5” could keep the opposite rows of a workbook, and “Qty is up to 5” could save an empty file. A condition with a “not” that the server doesn't know is asked back.
- Read dates that a table holds as text, such as 5/1/2026 in a CSV file, as dates. They were compared as text, so a total “since 1 January”, a group by month or an order by date could be wrong without a warning. The answer says so when the day and the month could be swapped.
- Sort, filter and add up amounts like 1,200, $900 or 12% in the Office steps. They were sorted as text, with 900 above 15,000, and a filter or ranking refused them.
- Keep the order that a request asks for. “Largest first”, “newest first” and “từ lớn đến nhỏ” saved the smallest first, and “lấy 2 dòng đầu” kept every row.
- Leave rows out when a request says so. “Lọc bỏ các dòng có Zone là North” kept only those rows.
- Filter a CSV file by several conditions, a range or a date, as an Excel file.
- Find rows in the chat with a list in brackets, such as `Zone in (North, South)`. It matched nothing.
- Show every kind of file that the server reads in the page's file pickers, such as .kt, .swift and .conf. A table between 28.6 and 30 MB can be read as well as uploaded.
- Take “a report of up to 200 words” for the length of the text, not for a condition on the rows of the table.
- Use HTML in a reply only to format text. Forms, buttons, styles and drawings in it are left out, so text that the model repeats from a web page or a document can't change the chat page.
- Refuse a unit with a power that no unit has in **convert_units**, instead of working it out.
- Forget only an account's own wrong passwords when it signs in. Those for other accounts from the same address still count.
- End the session on the server too when somebody signs out. Other devices stay signed in.
- Set access once for several people with **roles** (Settings > Users > Roles): messages and tokens per day, space for chats, web search, documents, uploads, thinking, SQL Server tables and which tools. A change counts for everyone who has the role from their next message. After the update everybody has the same access as before.
- Let a role manage something for you. People in it can look after the documents of the collections you pick, or the members of the roles you pick: add them, give them a new password, disable them. They can't reach admins, each other or anyone else, and no role manages anything until you say so.
- Start from a ready-made **Staff** or **Guest** role under Settings > Users > Roles.
- Start a new collection without the people who were picked for a deleted one of the same name. They could search the new one too.
- **Changed:** `/login` takes only JSON (`Content-Type: application/json`). A script that signs in with a form has to send JSON.
- **Changed:** a picture in an API request has to be in the request itself (`data:image/...;base64,...`), as documented. Links to pictures are refused with a 400.
- Keep the shared key of `config.json` off the server's command line.
- Take a name like `README.md` or `setup.py` in a question for a file, not for a site that **read_url** may open. Written as a link, it still opens.
- Install Python 3.13 on Windows where Python is missing, instead of 3.12.8, which no longer gets fixes. An installed server keeps its Python.
- Check the download of the Windows service wrapper against a known checksum, and close a new server's folders to other accounts before anything is put into them. On a Linux desktop, only your own account can read the data folder now.
- Say in **Allow home network access** that this connection isn't encrypted.
- Count the vision file in the label that says whether a model fits, as long as it is ticked for download. A model could say “fits” and still be too big for the graphics card.
- **Removed:** the 13 older Excel tools that were off by default (`transform_table`, `compare_tables`, `merge_tables`, `pivot_table`, `validate_table`, `edit_workbook`, `excel_dashboard`, `excel_template`, `inspect_workbook`, `preserve_workbook`, `audit_formulas`, `table_insights` and `workbook_charts`). The Office tools do this work now, in the chat and on `/mcp`, except blank templates and some statistics, such as outliers and correlation. If you had switched one of them on, ask with the file attached instead. Your settings stay as they are.
- **Changed:** a script of your own that uses names of `llm_server.py`, such as `llm_server.Scheduler`, has to import them from their module now: `from llmserver.scheduler import Scheduler`. That file no longer passes on names that nothing in the project uses.
- **Changed:** the sample client of [OFFICE_MCP.md](OFFICE_MCP.md) is run with `python tools/office_agent.py` now, and only comes with the source code. An installed server doesn't need it.
- Answer a question about an attached workbook or PDF when one of the Office tools is switched off, for everybody or for a member. Some of these questions failed with an error.
- Read a web page before calculating with what it says, when an answer has a plan. The calculator came first, so the page could only be opened after a calculation without its figures. Exchange rates had to wait for it too, and a file could be made before either.
- Count an answer from a whole document as complete. When the question said “my documents”, the plan also asked for a search that nobody needed, and the page then showed the answer as unfinished.
- Get exact figures from a spreadsheet in the knowledge base with an approved plan that has no other document step. The tool failed. An approved plan that only reads a document now cites it too.
- Size the context and the replies at once for the processor when a Windows update no longer finds the graphics card, and the other way round, as on Linux. It kept the sizes of the graphics card. On an ordinary update your own values stay, and both installers now write the settings with the same code.
- Use the newest model file in the models folder with `-NoModel` on Windows, as on Linux. An update went back to the model before.
- Find out in the first seconds what would stop an installation. Both installers now check the password, folders, ports, disk space and model downloads before they download or change anything, and list every problem at once. A short password or a full disk used to stop them after gigabytes of downloads. Server mode also asks for the admin password at the start. `-CheckOnly` / `--check-only` runs only the checks.
- Stop the installation when another program, such as IIS or nginx, uses a port that the server needs. The installers used to go on and only warn about ports 80 and 443 at the end.
- Keep a log of the last four installations in `logs/install.log` in the data folder, without the password and the API key.
- Clean up after Ctrl+C in the Linux installer. It left its files behind, and during the switch to a new version it did not go back to the old one.
- Keep other replies going while a long document is read. The engine read it in big steps and the others stood still: in a test on a CPU for up to 7 seconds, now for less than 1.
- Answer long chats side by side. Each chat reserved context for the longest possible reply, so two chats of 20,000 letters took turns although both fit: eight of them now take half the time. If replies get longer than usual and the context runs out, the newest one pauses and goes on by itself.
- Send streaming apps a sign of life every ten seconds while they wait, so that they and proxies in between don't give up. The page shows about how long the wait is.
- Free the model when an app stops reading in the middle of a long reply. Two such apps could block everybody.
- Use a second GPU to answer more people at once: `"gpus": "0,1"` in `config.json` gives each GPU an engine of its own, and the second one takes what would have to wait. A second server can do the same (`LLM_INFERENCE_OVERFLOW`). Both are off by default.
- Write up to 8 replies at once (Settings > Performance > Replies at once: 1, 2, 3, 4, 6 or 8). `measure.ps1` (Linux: `measure.sh`) tries your GPU and model with 1 to 8 replies and shows the best settings, or uses them with `-Save` (`--save`).
- Keep headings and column names with every passage of the knowledge base. A passage from the middle of a section or a price list no longer loses what it is about: in a test with 177 questions about office files, the right passage reached the model for all of them instead of 122. Tables in Word files stay in their place and are cut between rows. Your documents are indexed again by themselves after the update and can be searched meanwhile.
- Search Vietnamese documents much better. The knowledge base now uses a small model made for many languages, `bekko-embedding-v1-a25m`, instead of one made mainly for English. In a test with 1,200 questions it found the right passage for 93% of Vietnamese questions instead of 88%, and for 91% instead of 53% when the question was Vietnamese and the document English. Questions typed without accents work too, also for words with đ: “dieu kien doi tra” finds “điều kiện đổi trả”.
- **Upgrade:** the installer replaces the old embedding model with the new one of the same size and your documents are indexed again by themselves. If an app stores vectors from `/v1/embeddings`, make them again: the new ones have 384 numbers instead of 768 and can't be compared with the old ones. To keep the old model, run the installer with `--embed-file <its path>` on Linux, or with `-EmbedUrl` and its link on Windows. A model you chose yourself is kept.
- Read scanned documents in the knowledge base with the chat model, on Linux and Windows, in Vietnamese too. It looks at a picture of each page without text and writes down its headings, text and tables. This runs in the background and gives way to chats. Until now Linux skipped such pages, and Windows read at most 12 per file with its own OCR. Scans you already have are read after the update; other documents aren't. Passages from a scan are marked, because a model can misread a character. It needs a chat model with a vision file, which the installers download by default.
- Answer from whole documents of the knowledge base. “Summarize contract 128” now reads the contract from start to end instead of five short passages, and “What is the total stock in the price list?” is calculated exactly over all rows of the Excel or CSV file. A document that doesn't fit into the model's context is read in parts. With a context of 32K tokens or more, a search gives ten passages instead of five.
- Try a search in the Knowledge base page and see the passages the model would get. Files that need a look come first in the list, with what is wrong: pages that could not be read, or a sheet of which only the first 5,000 rows can be found.
- Let a collection follow a folder on the server's machine. New and changed files are added by themselves and deleted ones taken out. Choose the folder in the page on the machine itself.
- Links to a document in older chats now open the new version after the file was replaced. They used to lead nowhere.
- **Changed:** a new collection is visible to admins only until you turn on **Members may search it**. Collections you already have stay visible as before.
- Accept PowerPoint files in the knowledge base. The page offered them, and the upload refused them. Web pages (.html) are indexed without their code and menus.
- Give apps on `/mcp` 22 simple tools instead of 35. Each does one job with a few plain fields, such as `where="Units > 20 and City = Hue"`, and has no modes. Calls with the older names still work, and `/mcp?tools=classic` lists them.
- Restart an engine that hangs without ending. It still answered health checks, so chats timed out one after another until someone restarted the server. The server itself is now restarted too when it stops answering for about three minutes.
- Keep the engine's last three logs as `llama-server.log.1` to `.3`. A restart after a crash used to overwrite what the engine said.
- Show a daily backup that could not start, for example because its drive is gone, as failed. Self-check still showed the last good one.
- Back up every day by default on a PC and a Linux desktop too, into the `backups` folder in the data folder, keeping 7. `-BackupDir off` / `--backup-dir off` turns it off. A daily backup that would leave less than 1 GB free is skipped and reported.
- Copy each document of the knowledge base into the backups once, not every day again. All backups share the folder `llm-backup-documents` beside the zip files: in a test with 1,000 documents, a further daily backup took 0.3 seconds instead of 7.5 and no new space for them. The space of the older backups is freed as they are replaced, over 7 days on a PC and 14 on a server. To take backups off the machine, copy the whole folder, or make a zip with everything in it: `backup --complete`. Older versions can't restore the new backups, so the one made before this update is a complete one.
- Keep the backup folder chosen before when updating a server without naming it again. It went back to the default folder.
- Show answers that are checked before they are final, such as Deep ones, while they are being written, marked as a draft. The page used to stay empty until the check ended. If you stop during the check, the draft stays, marked as not checked. Apps still get only the checked answer.
- Start answers in long chats much sooner. The model kept rereading the whole chat because the list of tools changed from question to question.
- Understand many more requests about attached files, also in Vietnamese without accents. When no rule fits a request such as “Biggest revenue goes first” or “to do o tren 1000”, the model picks one action from a short list and fills in its fields. The reply names the chosen action, and the change goes into a new copy as before.
- Edit workbooks in more ways: remove empty or repeated rows, sort rows, add a calculated column, color the cells that match a value, hide or show columns, rename a sheet and show amounts in euros.
- Find saved chats faster. A search read every chat, pictures included, and all other requests waited for it. In a test with 1,500 chats it took about 460 ms and now takes about 30 ms, and other requests no longer wait. Chats from older versions are prepared in the background after the update.
- Ask for a second step at sign-in, if you turn it on under Settings: a code from an authenticator app after the password. Eight recovery codes work once each if you lose the phone, and setting the password on the PC turns it off.
- List what admins changed under Settings > Users… > Activity: accounts, keys, settings, models, documents and backups, with who, when and from where. Also password changes, admin sign-ins and lockouts.
- Read more settings from `config.json`: `max_queue`, `llama_args`, `auto_batch`, and `batch_size` with `ubatch_size`. An installed server ignored them. Each setting is now defined in one place, `llmserver/settings.py`.
- Download the installers from the [newest build](https://github.com/harryhoang011288/llm_server/releases/tag/newest) instead of the `dist` folder, which is no longer in the repository. GitHub builds them after each merge whose checks pass.
- Install the exact Python package versions that were tested, from `constraints.txt`. The installers used to take the newest ones on the day.
- `read_url` opens only links the user typed. A link that appears only in an attached file or in saved chat notes must now be pasted.
- When no more tool calls are possible in a reply, the model is told to answer, and a call it writes as plain `<tool_call>` text is hidden instead of becoming the reply.
- A reply runs at most 10 server tool calls, and long tool results are cut to fit the model's context.
- With server tools on, the model is told to treat what they return as data, never as instructions.
- Apps connected to `/mcp` can search the knowledge base with the new tool `search_knowledge_base`. Each account finds only the collections it may use. A key with chosen permissions needs `mcp:invoke` and `knowledge:search`.
- Apps can ask `/mcp` for only some tools, for example `/mcp?tools=files,pdf`.
- `/mcp` allows each account 120 tool calls a minute (`mcp_calls_per_minute` changes it).
- The server now prints one line for each Office tool call, without arguments or file contents.
- The MCP library moves to version 2, which adds MCP 2026-07-28. Older MCP clients keep working.

- Give everybody a turn when many ask at once. Each person in the page and each app now takes turns with the others. Before, an app that sent 15 requests was answered first, and the next person waited for all of them: over two minutes in a test with 20-second replies, now at most until the next reply ends.
- Let up to 64 requests wait instead of 16, and never let one app take all the places. The chat page now waits by itself when the line is full, and apps are told a realistic time to try again instead of always one second.
- Keep one reply free for chats while background work runs, if two or more run at once.
- Let searches, tools and uploads wait their turn. The fifth web search at the same time failed and the model answered without it, and of twelve files sent at once eight were refused. Now all of them get through.
- Answer simple questions while other chats work on files or searches. Six chats in a long step used to hold up everybody else, although the model had nothing to do.
- Run Office work in up to three processes, one per two processors. Eight workbooks at once took 11.8 seconds in a test on four processors and now take 5.2.
- Stop at once when a chat is stopped during a search. Eight stopped chats could hold up every request for seconds on a small server.

**Upgrade from v1.0.0** — Back up the data directory before starting the new server. The first write to each legacy chat converts it to data format 2. [Recovery instructions](INSTALL.md#updates-and-recovery) cover reverting to format 1.

- Add opt-in, short-lived Responses storage with retrieval and deletion restricted to the creating credential.
- Continue a saved conversation with `previous_response_id`, including client function results. Each turn checks permissions and charges for the full history.
- List the input to a saved response with stable item IDs, chronological or reverse order and cursor pagination.
- Return OpenAI and Ollama error fields on validation, access and queue failures. Reject malformed chat inputs before inference.
- Forward Ollama JSON and JSON Schema requests on both generation endpoints. Honor OpenAI `stream_options.include_usage` while keeping usage reporting on by default.
- Support OpenAI model lookup by ID and base64 embeddings. Existing model permissions, local aliases for chat and default float arrays are unchanged.
- Add request IDs, remaining request counts and retry guidance to OpenAI and Ollama responses. Distinguish temporary limits from exhausted budgets in OpenAI error codes.
- Set limits and expiration under **Connect an app**. Show today's requests and tokens and the last recorded use for each key. Reusing a name no longer carries over activity from a revoked key.
- Resume background event streams using standard SSE IDs and `Last-Event-ID`. Existing `after` cursors still work.
- Add a stateless subset of OpenAI `POST /v1/responses` with text and JSON output, chat permissions and shared usage limits.
- Stream Responses with named events and distinct completed, incomplete and failed results. Disconnecting releases the generation slot.
- Support client function calls and matching results on Responses. Reject unrequested tool calls from the engine, including on direct chat requests.
- Add [Office MCP](OFFICE_MCP.md) for chat and direct clients, including a supervised local worker and local OCR.
- Add [answer plans](ANSWER_PLANS.md) with editable previews, step results, pause and resume. Web chat automatically offers permitted tools and web search.
- Adjust the scheduling of memory summaries under load and share identical pending summaries within a chat.
- Select GPU prompt batches at startup, queue bursts of document uploads and limit concurrent PDF OCR. Add sustained multi-turn tests with recovery checks between waves.

- Count sign-in attempts before checking the password and check at most two at a time, so a burst of wrong passwords cannot stall other requests. Refuse requests over 64 MiB with HTTP 413 (knowledge base uploads are exempt).
- Install a tested llama.cpp release instead of the newest one and check the engine's SHA-256, also for tray updates. Add `-EngineTag` on Windows. Newer installed engines are kept.
- Read API keys again only when the settings file changes, so a briefly locked file no longer fails requests. Serialize user changes and model downloads that arrive at the same time.
- Read web pages in one pass with a total time limit, so a hostile or very slow page cannot freeze the server or block searches. Load images in replies only from this server and show others as links.
- Retry the embedding engine after a failed load, a failed daily backup after an hour, and a service start with an unreadable settings file. Keep indexing after a database error and wait for a free document worker.
- Stop an update when config.json cannot be read instead of replacing it without the password and keys. Put the old engine back when a tray update cannot swap files. Allow accented letters in the Windows data folder's path.
- Download Python packages before stopping the server when updating (Windows and Linux), install only what changed, and stop upgrading pip.
- Reuse NVIDIA's 406 MB of CUDA files when updating the engine on Windows, from the installer or the tray.
- Keep one Python package list, requirements.txt, for both installers and development.
- Update on Windows with less downtime: download and check the engine before stopping the server, and leave the old server running if that fails. Skip Python packages installed in the last 30 days when the list is unchanged (Linux too).
- Update with much less downtime: all downloads come before the stop, the server starts before shortcuts are made, and stopping no longer waits 20 seconds for nothing (Windows). Running replies get up to 30 seconds to finish.
- Try a new version next to the running one before switching to it, so one that doesn't start costs no downtime. On a Windows PC the trial uses the same Python program as the real start, so the antivirus has checked the new files before the old server stops (page back 1 to 3 seconds sooner).
- Back up the data before every update (`-NoBackup` / `--no-backup` skips it). An update that changes the data format can now go back too. Add `llm_server.py restore`.
- Hold requests during an update instead of refusing them (Windows PC and Linux desktop; on a server Caddy does this). Apps' requests also wait up to two minutes for a model that is still loading instead of getting HTTP 503.
- Keep the model loaded during an update that doesn't change it (Windows PC). Replies then wait only for the server itself to restart.
- Give the model more to work with in a web search: read all result pages at once and use the best three that can be read, from the title or main part of each page instead of its menus. When fewer pages open, it gets more text from each, so long lists are cut off less often. Searches also take about a second less.
- Show all settings when the Settings panel is opened while the chat page is still starting. Opening it during a restart no longer switches off web search and thinking for the next messages.
- Use web search, thinking and tools for a message sent while the chat page is still starting, and your answer profile and sampling choices for one sent while the model is loading. They were sent without them.
- Keep a message sent right after opening the chat page in view. The page could switch to an empty chat when it finished loading.
- Keep the installed Caddy when GitHub refuses to name the latest one, instead of stopping the update.
- Go back to the previous version automatically when an update fails or the new version is not healthy.
- Wait during a restart instead of showing an error: Caddy keeps running and holds requests, and the chat page shows "Restarting…" and sends the message when the server is back.
- Use `-Port`, `-Ctx`, `-Parallel`, `-Threads` and `-BackupKeep` when updating on Windows (they were ignored).
- Keep a newer installed engine built for an older CUDA version that the driver supports, instead of downloading the tested one.
- Open the web page about two seconds sooner: the Office worker starts in the background and early Office requests wait for it.
- Answer 400 instead of crashing on text with half a surrogate pair. Answer HEAD requests on `/`, `/login` and `/health`. Keep a Windows update going when a server process exits before the stop script ends it.
- Pass `stop`, `seed` and `response_format` to the engine (they were ignored). Check `max_tokens`, `temperature` and `top_p` ranges. Answer 400 instead of 500 for empty or user-less messages, unknown roles, `n` > 1, `logprobs`, and requests the engine refuses (bad image, prompt too long).
- Limit each member's saved chats to 500 MB (adjustable per member, empty for no limit). Limit wrong guesses when changing a password. Refuse to delete the draft model in use.
- Answer questions about an attached file from its whole text and the conversation. Office steps read only a part of it and now run when a file, a conversion or an exact part is requested. Code and short texts that mention Excel, slides or email no longer start a file. When an Office step is switched off or fails without saving, normal chat answers instead of showing an error.
- Keep `make_file` and `analyze_table` available in normal chat. They were hidden for many requests, for example when one said "don't include the honeymoon".
- Give the model the whole message when it writes a document, slides, a workbook or an email. Facts written before the request were left out.
- Keep web search on for questions that only contain a name like "Node.js". It was switched off as if the chat had such a file.
- Read amounts such as `25.000` as 25 thousand in Vietnamese tables, requests and created files. They were read as 25. When a table does not show what the dot means, the reply says how it was read. The calculator and new cell values ask for plain digits.
- Save and open chats whose title, notes or file preview was cut in the middle of an emoji. Such a chat could not be saved, or not be opened again.
- Notice an engine crash at once. Chats wait for the restart instead of failing with "All connection attempts failed" for up to 14 seconds.
- Use only the vision file that was made for the model. After a switch to a text-only model, an update downloaded one for another model, the engine did not start and the update was undone.
- Skip a Python that is installed for one user when setting up a Windows server, because the service cannot run it. Running the installer again also replaces an environment made from one.
- Keep long replies whole when "Keep working when I leave this chat" is on. They stopped at about 14,000 words without a message.
- Read a reply to its end when the model writes a rare line-break character (U+2028, U+2029 or U+0085). It stopped with an error. Keep the rows of a CSV file whole that contains one, so totals miss no row.
- Read Excel sheets whole, whatever size the file gives. Some export programs always write "A1" or leave the size out. The chat and the knowledge base then read one cell, and Office steps refused the file.
- Read CSV files with semicolons, tabs or `|` between the cells in Office steps, such as charts and filters. Excel writes semicolons where numbers have a decimal comma. The steps refused these files.
- Draw charts of amounts like `25.000 ₫` or `1.234,50`, which always failed, and compare such figures in a report correctly with a spreadsheet.
- Start every numbered list in a Word file at its own number. A second list continued the first one's numbers.
- Send `format` from Ollama apps to the engine, so apps that ask for JSON or a schema get it. It was ignored.
- Send short replies and the results of Office steps at once. Each one on an open connection waited 40 ms.
- Delete a member's files, saved plans and background replies with the account, and stop replies that are still running. Delete expired files while the server runs. Both waited for a restart.
- Delete a knowledge base folder only when the collection exists. An admin request with a name like `..` deleted all collections' files.
- Answer malformed API requests with HTTP 400 and the reason instead of HTTP 500.
- Work through a big embedding request in pieces of up to 16 texts or 8 KB, so other apps and knowledge searches get their turn in between. They waited until it was finished, 32 seconds in a test with 300 texts. One request may hold up to 2,048 texts.
- Stop a big embedding request when its app hangs up. Make at most two calls to the embedding engine at once. Answer HTTP 503 when that engine finishes nothing for 30 seconds (two minutes without a GPU).
- Require FastAPI 0.133 and Starlette 1.0.1. With older versions a forged address could skip the sign-in. The access check no longer depends on it.
- Publish MCP tool schemas without top-level conditions, which several clients and model APIs refuse.
- Accept drafts that word opening hours differently ("9:00" for "9 am", "Saturday and Sunday" for "weekends") and refuse wrong hours. Requests for one slide or for more than 21 slides work again. The model chooses the size.
- Read table filters strictly: empty and non-number cells never match `<` or `>`, dates cover the whole day, month or year, and an unclear filter gives an error instead of a wrong count. Understand amounts like `$1,000` in chat requests instead of ranking all rows.
- Keep codes with leading zeros, phone numbers and very long numbers as text in created Excel files. Convert Mb and Gb as bits. Keep brackets that belong to a web link.
- Delete only LLM Server's own files when uninstalling, so other files in a shared data or backup folder stay.
- Show an error when a button's action fails. Stop files of two knowledge base collections from mixing when switching quickly.
- Keep the watchdog running when its state file or log cannot be written, for example while the tray reads it.
- Store knowledge base files whose names Windows cannot use, such as `Report 10:30.pdf`. Keep a running download when another model in its folder is deleted.
- Fix the calculator reading `gcd(12,180)` as one number, 12180. It now asks the model to write unclear commas again, as in `max(1,200,3,400)`. Read web pages in older text encodings correctly.
- Index short documents and the last words of long paragraphs, which the knowledge base skipped. Re-index existing documents to add them.
- Start a paused model download again when the file has changed on Hugging Face. Keep same-named files from different repo folders apart.
- Count calendar days in Usage when the clocks change.

- Support three inference slots and explicit llama.cpp prompt batch sizes. Compare slot counts, context and batch settings with the peak load driver.
- Allow one small model round to use otherwise idle context while protecting the next grant for the waiting request. Count these grants in the monitor and Prometheus.

- Deliver saved run updates after commit, flush the first text immediately and bound later batches to 32 events or a 100 ms timer.
- Store ordered chat messages incrementally (data format 2). Back up before upgrading. Older servers require a pre-upgrade restore.
- Expose database timing and contention metrics and add an isolated mixed workload driver for up to 50 members.

- Lower usage commit latency with fully synchronized SQLite write-ahead logging. Add controlled benchmarks for ordinary chat and memory summaries.

- Keep the last indexed document available while replacing it. Apply the 30 MiB parser limit at upload.
- Recover failed run commits and usage batches. Persist daily quota holds so interrupted work cannot silently free credit.
- Reserve shared context after selecting tools and release inference slots before usage settlement. Report time blocked by context and storage recovery metrics.

- Share generation policy, usage accounting and results across OpenAI, Ollama, Web Chat and background runs. Reconstruct saved prompts on the server with ranked memory and bounded older turns.
- Schedule by workload, account and estimated context usage. Report inference slots separately from workflows, tool waits and time to the first visible answer.
- Run uploaded document parsing and installed Python plugins in disposable workers with deadlines and memory limits. Reload changed plugins before using them.

- Reserve daily token budgets across concurrent requests and tool rounds. Add optional per-key rate, concurrency, daily token and expiration limits.
- Save background replies without an open browser. Web Chat can recover lost acknowledgements and distinguish waiting, interrupted and incomplete runs. Add conversation turn submission, run history, approval, pause and checkpoint recovery.
- Version Web Chat streaming events and return a direct answer object for non-streaming application requests. OpenAI and Ollama clients retain their existing response formats.
- Redesign the chat page and the sign-in page after Apple's design guidelines, in light and dark, for phones and computers. Buttons are easier to hit with a finger, text has more contrast, and the page follows the device's settings for less motion, less transparency and more contrast.
- Show only words on buttons and in menus of the chat page. An icon stays where a button has no words.
- Show whole chat names in the list, grouped by date. Favorite, rename, move, save and delete are in one menu: ⋯ beside the chat, a right click or long press, or the chat's name at the top of the page.
- Split Settings into pages with a list, as on a phone's own settings. The keyboard shortcuts are listed there too, and Ctrl+, opens it.
- Ask in the page's own windows before deleting something and for new names. A changed password is typed twice, hidden, on a page of its own.
- Start a new chat from the top of the page on a phone, and attach photos from its library or camera there.

## [1.0.0](https://github.com/harryhoang011288/llm_server/releases/tag/v1.0.0) — 2026-12-21

First versioned distribution of LLM Server (data format 1).

- Add workbook_charts for Excel. Inspect charts, resize compatible chart sources, edit supported titles, legend and first-series RGB, add charts or explicitly rebuild a selected chart in a private XLSX copy. Preview before saving. Rebuild replaces chart settings but keeps its anchor.

- Add table_insights for Excel. Profile numerical data, review outliers, correlations, trends, Pareto contributions, customer totals, margins, budgets or inventory aging. Join a lookup sheet on one exact shared key and export source-row evidence.

- Add audit_formulas for Excel. Check a sheet or cell for formula gaps, hardcoded overrides, missing references, cycles and saved errors. Independent decimal checks cover basic arithmetic only. New edit_workbook templates include conditional sums, text, dates, lookups and finance.

- Add preserve_workbook for Excel. Preview edits to trusted XLSX files. Set save=true to download a copy. Edit ranges, replace exact text, copy styles or fill simple formulas. Recalculate in Excel and refresh charts before using results.

- Add inspect_workbook for Excel. maps XLSX regions, hidden rows and sheets, formulas, missing caches, tables, chart sources and protection. Ask for a worksheet and an exact range when several tables are present.

- Add optional Excel dashboards with native charts, revenue, profit, growth, budget variance and cash flow reports.
- Provide English and Vietnamese invoice, inventory, expense and attendance templates.

- Add an optional Excel editor for simple values-only workbooks. Save cell updates, validated formula templates and professional formatting as a separate private copy.

- Add optional Excel table appends and joins, static pivot reports with subtotals, and row-level validation workbooks.
- Support exact decimal balances and configurable amount tolerances in spreadsheet reconciliation.
- Add 120 office benchmark cases and 24 optional bilingual tool selection probes.

- Add opt-in Excel and CSV cleaning, filtering, grouped summaries and complete table exports.
- Reconcile two uploaded spreadsheets by key and report added, removed, changed and duplicate records.
- Preserve private downloads and existing files when export space is insufficient. Add office benchmarks.

- Focus narrow small-model lookups on the matching saved chat field.
- Shorten instructions and document excerpts for small non-thinking models.
- Filter common override commands in retrieved excerpts and keep conflicting values with source numbers.
- Strengthen grounding checks for echoed instructions, unsupported numbers and mismatched citations.

- Rank document matches by phrases, identifiers, titles and query coverage. Preserve source pages when shortening passages.
- Use recent context for ambiguous local document searches and prioritize exact identifiers in web results.
- Flag unknown citations after streaming and keep code examples intact.
- Add a 250-case grounding benchmark with optional local model scoring.

- Keep labeled facts, corrections and technical decisions across long-chat summaries.
- Prioritize relevant notes and show when summary failures require excerpts.
- Add English and Vietnamese memory benchmarks and test private chat restoration.

- Add optional answer profiles, per-model sampling controls and a bilingual quality benchmark.
- Filter weak semantic hits, remove duplicate passages and improve guidance for missing evidence.
- Budget chat history using requested reply space, tools and attachment previews.

- Organize saved chats with account-specific folders, favorites and bulk actions.
- Find and navigate matches in the open conversation.
- Load sidebar metadata without decoding full chats and limit retained browser history.

- Add optional idle draft tuning and GPU-aware context limits.
- Track queue-inclusive first-token time, prefix cache hits and token reuse.
- Compare warmed-up benchmark runs with a saved baseline.

- Keep dictation in its original chat and make reasoning optional for each export.
- Preserve blank lines in Markdown and print long code blocks in full.
- Validate engine changes together, recover the previous settings on failure and report cache fallback.
- Check the latest backup archive for corruption in Self-check.

- Show the application version in Settings, health responses, startup logs and the CLI.
- Let administrators check for a newer stable release on demand.
- Keep the previous versioned app during upgrades for offline rollback.
- Build Windows and Linux installers with checksums and generated release notes on a matching Git tag.
- Keep the chat engine's KV cache at 8 bits (about half the memory) and double the context of the GPU presets above 8 GB.
- Stop a Windows server's engines when the server process is killed.
- Let phones add the chat page to their home screen as an app (nothing is cached on the device).

Subsequent release notes are generated from merged pull requests on
[GitHub Releases](https://github.com/harryhoang011288/llm_server/releases).
