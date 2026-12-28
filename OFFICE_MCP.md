# Office MCP

The server accepts MCP Streamable HTTP POSTs at `/mcp` on the same host and port as chat.
Use a native MCP client with a bearer API key belonging to the intended account. Use HTTPS
remotely. A direct, trusted loopback connection without credentials runs as the local admin.
Browser origins and cookie-only remote sessions cannot use this endpoint. Each request is
stateless and rechecks account and tool permissions.

The endpoint speaks MCP 2026-07-28 and the older versions that start with `initialize`.

## Fewer tools for a small model

All the tool definitions together can fill a large part of a small context window. An app can
ask for only the tools it needs by adding `?tools=` to the address, with area names, tool
names from the [tool list](#the-tools), or both.

```text
http://127.0.0.1:8000/mcp?tools=files,data,create_file
```

The areas are `files`, `data`, `documents`, `pdf`, `slides`, `web`, `work` and `knowledge`. Discovery
lists only those tools, with only the fields that the area needs, and a call to any other one is refused.
This never adds permissions. An unknown name returns HTTP 400.

`?tools=classic` lists the [older tools with modes](#tool-catalog) instead, alone or with area names.

## Search the knowledge base

`search_knowledge_base` finds passages in the [knowledge base](README.md#knowledge-base), the
collections of documents an admin adds under **Settings > Knowledge base…**. Use `/mcp?tools=knowledge`
for an app that needs nothing else.

```json
{"name":"search_knowledge_base","arguments":{"query":"nghỉ phép bao nhiêu ngày","max_results":3}}
```

| Field | Meaning |
|---|---|
| `query` | What to look for, up to 1,000 characters. English or Vietnamese. Words also match without their accents: `dieu kien` finds `điều kiện`. |
| `max_results` | Optional, 1 to 10 passages (default 5). |

It searches every collection the account may use. Each passage has its `document`, `collection` and
`text`, the `heading` it stands under if there is one and, for a PDF or slides, `page`. `scan` marks text that was read from a picture of the page: check its numbers. An exact code in the
query, such as `E731`, must appear in the passage, its heading or the document's name, as in web chat. With no match the list is empty and a note says so. To search one
collection, or for scores and document IDs, use [`POST /v1/kb/search`](TECHNICAL.md#7-http-api-reference).

An account finds only what it can search in web chat:

- The tool is listed only when the account has a collection to search. Members need **Docs** in their
  limits and find only what is in their own collections.
- It needs neither uploads nor the Office tools, so a member without those can still search.
- A key with chosen permissions needs `mcp:invoke` and `knowledge:search`. These two alone give an app
  document search and no Office tools. Older keys without chosen permissions can search too.
- A search counts toward the account's and the key's token and request limits. Over a limit it returns
  `QUOTA_EXCEEDED` or `RATE_LIMITED`.

`search_content` is a different tool. It looks for an exact phrase in the account's own files, by their file IDs.

## Call limit and log

Each account can make 120 tool calls a minute through `/mcp`. A call over the limit returns
`RATE_LIMITED` with the seconds to wait. Set `mcp_calls_per_minute` in `config.json` to change
the limit, or to `0` to turn it off. Web chat is not counted.

The server prints one line for each Office tool call, from web chat or `/mcp`, and each document
search on `/mcp`, with the account ID, the operation and whether it succeeded. Arguments and file
contents are not logged.

## Use the tools in web chat

Start the server with a model and chat template that support native tool calls. Attach a file
with the paperclip or request a new document. Web chat uses these tools automatically.
For example, try the following requests.

- “List my saved files.” Then refer to a result by its full filename.
- “Read cells A1:B5 of Sales.xlsx.”
- “Rank the top five departments by total revenue in the attached Excel workbook. Create a
  bar chart, a Word report with the top five table and chart, and a PDF copy.”
- “How many pages are in the latest PDF?”
- “Create a PowerPoint presentation about onboarding new hires.”

For the ranking example use an XLSX with unique first-row headers, a Department column
and numeric Revenue values. Check the selected columns, results and generated text.
The reply includes download buttons for the summary workbook, chart, report and PDF.
The original stays unchanged. Review the plan before execution if you want to check the
proposed actions. A saved plan can reuse completed steps, including downloads that still
exist. If a write was interrupted, check the saved files before starting over.

**Which requests use these tools.** Chat runs Office steps when you ask for a new or changed
file, a conversion, one exact part of a file (a page, slide, cell range, sheet name, row count
or quoted phrase), the contract lines about terms that you name (such as penalties), or your
saved files. Other questions get a normal answer. For “Summarize this email”, “Check this
contract for risks”, “List the action items” or “Total Amount by Region” the model uses the whole
attached text, the conversation and `analyze_table`. Code, ideas and short texts are answers
too, even when they mention Excel or email. When a step is switched off or fails before it
saves a file, normal chat answers instead if it has the tools and the text for the request.

When the model writes a document, slides, a workbook or an email, it sees the conversation,
your whole message and the attached text. Older messages are left out first if the
context is too small.

The chat host recognizes common English and Vietnamese requests, narrows the available
actions by file format and account permissions, and asks the model for uncertain
arguments one step at a time. With a task plan, steps with all inputs bound skip inference. The host binds file IDs, explicit ranges and supported
ranking constraints and validates the remaining arguments. It offers one correction for a
malformed call. A report passes real output IDs from one step to the next. Other requests
use the existing chat tools. This covers specific workflows and individual actions.
For more complex combinations, ask for one step at a time. Document reads can cover just
one page or excerpt. The model can still choose an incorrect argument or miss an intent.

When no rule fits, or the rules found only a step that reads a file you ask to change, the
model picks one action from a short menu (`llmserver/office_menu.py`). The menu lists only
actions for the attached file types that your account may use, plus “none”, which leaves
the request to normal chat. The model then fills in the action's fields, choosing columns
and sheets from the file's real ones. The reply says which action it chose. Questions,
refusals such as “don't change the file” and requests for a text to read skip the menu.
It costs one short extra answer from the model, and every change goes into a new copy.

A request that names its rows by values of the attached table, by amounts, by dates or as
“the 5 largest” needs no model (`office_asked.rows()`): “Export the unpaid orders from Huế or
Hà Nội between 2 and 5 million since June, sorted by Amount”. Vietnamese without accents works
too. An amount without a column goes to the only column that holds amounts, and a date to the
only column with dates. “5 triệu” and “5 million” become 5000000 unless a header has its own
unit, such as “(million)”. A month without a year is of the year in that column, if there is
only one. The reply lists the conditions. A mix that one filter can't do, such as “paid over 5
million and unpaid over 1 million”, takes two requests. With any other word the model fills in
up to four conditions. Each value that the request takes from the table and each amount has to
be among them. The last word of a name finds everybody with it in a column of people: “the
orders of An” are those of Trần Văn An and Nguyễn Văn An.

One cell that a workbook request names by its row, “Mark 1003 as paid” or “Đổi số tiền của D003
thành 2,5 triệu”, needs no model either (`office_change.py`), nor does a new column with a part
of another one, “Add a VAT column that is 10% of Amount”, an empty “Notes” column, or columns to
delete or keep, “Delete the Date column”. The name or number of the row has to stand in one row
only.

Pages and slides can also go: `organize_pdf (split)` takes `save`, which is `these` for the listed
pages, `others` to remove them, `first` or `last` to move them there, or `all` to keep every page
and rotate only the listed ones. Page
-1 is the last, and an empty list takes all pages. `delete` of `edit_slides (edit)` lists slides
to take out with their notes. `edit_word (edit)` adds a text at the end with `target=end`. For
`extract_pdf_tables`, `page_number` 0 looks for the table in the first 50 pages.

### Selecting spreadsheet actions

A range in a reply request is a source. “Put the readings from B2:D2 on one line”
and “Ghi các số đo tại B2:D2 trên một dòng” read the workbook. “Put 42 in B2”
and “Ghi 42 vào ô B2” update a copy. Give a single literal value and destination.
Use quotes around a sheet name with spaces or a value with leading zeros.
Quoted cell values cannot select another attachment. A refusal, a reported edit
or several possible values can stop the edit.

For a CSV or TSV, ask for a single comparison against an exact header, with
an optional sort. For example, “Filter rows where Units > 20 and sort by Price
descending” saves a filtered workbook. “Lọc các dòng có Units trên 20 rồi
tính tổng Sales theo Region” groups the matching rows in one query. Both
filter and aggregate permissions are needed to group a subset. The host
checks available headers and asks for clarification on ambiguous comparisons.
Keep numeric thresholds unscaled and use a decimal point. Both query modes
create files, so a reply-only constraint can leave the request unanswered.
Profiling counts missing and numeric entries per column. For a read-only answer,
try “Show rows here where Units > 5” or “Cho mình xem các dòng có Units > 5”.
“Show total Units by Region after a 12% increase” and “Tổng Units theo Region sau khi
tăng 12%” return projected group totals. These questions leave the attachment unchanged.

Ask for one figure in your own words: “Tổng doanh thu trong file này là bao nhiêu?”, “What is
the average unit price?” or “What would the total be if Sales rose 10%?”. Capitals don't
matter, but use the whole name of the column. If your question has a condition, such as “Tổng
doanh thu của Hà Nội”, the model answers it with **analyze_table**.

For a dropdown, give a range and quote each item, as in “Add a dropdown to C2:C20
with "New", "Done".” or “Tạo danh sách thả xuống cho C2:C20 gồm "Mới", "Xong".”
Use “Highlight rows in red where Units > 5” or “Tô vàng cả dòng khi Units > 20”.
If an edit needs more details, specify the missing range, values or criteria before retrying.

A chart or report can reuse a filtered or grouped result. An archive of a
workbook edit uses the saved copy. Each subsequent writer needs permission,
approval when enabled, and a successful preceding result. Review any outputs
already saved if a later step stops.

For an unresolved read of one upload, the reference client can offer the
model up to three permitted local tool families, restricted to applicable
modes. Weak or conflicting cues retain the permitted read menu. This does
not change native MCP discovery. New public modes should preserve the
family's permissions, file effects and result contract. Check for a repeated
unmet need before adding a family. Prefer a plan when the existing operations
already perform the individual steps.

For explicit questions about worksheets, chat and the reference client use the sheet
list and first-row headers from workbook inspection. The sheet count comes from the
number of worksheets. Inspection covers up to 30 headers per sheet, each limited to
100 characters. More general questions may still require a model answer.

For Word documents, place an exact body in quotes after “with the exact body” or
“với nội dung nguyên văn”. The host binds that text directly. It can also write a
simple weekday or weekend opening-hours notice from an explicit schedule.
Use “no heading” or “không có tiêu đề” to omit the visible title. Native callers
can pass `include_heading: false` in Word mode while retaining the document metadata title.
More complex drafts use the model. The client checks for unfinished content labels
and wrong or missing opening hours, and can request one correction before writing.
A draft may word times and days differently, such as 9:00 for 9 am. Review the result
for unsupported claims, missing context or other wording errors.

Automatic chat and the reference client's `--plan` mode distinguish common English and
Vietnamese instructions from requests for guidance or a delay. For example, “How do I
merge these PDFs?” and “Khoan gộp hai tệp PDF” both leave the files alone. Quoted
phrases in edits are values. “Set cell A2 to ‘Create a Word report’” writes the text
to a workbook copy. It creates no Word file. If a request mixes a prohibition with
another task, ask for the permitted task separately. These checks are language heuristics.
Clients that call MCP tools directly still decide which action to request.

For single-cell edits, give one destination and one value. “Enter ‘00412’ in cell
A4 of Dispatch.xlsx” preserves the leading zeros. “Điền số 37 vào ô B2” writes
a number. A filename inside the quoted cell value does not select a workbook.
Name the target workbook when several are attached. For slide templates, name
both roles, for example “Dùng Brand.pptx làm mẫu cho Talk.pptx”. The template
and destination can appear in either attachment order. For deck creation, an
explicit size such as “a four-slide presentation” or “PowerPoint bốn trang”
includes the cover. Sizes from 2 to 21 slides are exact. For any other
number the model chooses the size.

When requesting a ZIP, name the inputs to select a subset of attachments.
An archive after a supported edit uses the generated copies. Review the plan
when one request describes several actions or combines an edit with a question.

For an unresolved request or a broad document read, the host can also rank
local read operations. It maps English and Vietnamese phrases to shared concepts
such as worksheet headings, missing values, page counts and speaker notes.
For example, “What are the tabs called?” and “Cho mình biết tên các thẻ?”
can both select workbook inspection. The ranking uses the request and file
formats only. It runs locally without an embedding service or model download.
Weak or closely competing scores leave the original selection unchanged.
The ranker cannot add a write or web operation. Normal permissions and file
checks still apply to its choice.

When you describe a previous change, put the current instruction in a separate
sentence. For example, “Yesterday I changed cell B2. Now show me cell C3.”
and “Hôm qua mình đã sửa ô B2. Giờ cho mình xem ô C3.” both request a read
of C3. Selection and argument binding use the current request. Specify the
destination cell or slide number again for an edit. An earlier target can
help resolve a read such as “What is in that cell now?” A quoted numeric
correction such as “D8 should be 125” can supply the address and value when
you explicitly ask to apply that correction. Multiple or ambiguous quoted
values require clarification.

The automatic planner checks each proposed write against the current
instruction. For example, “Phúc will draft the reply. Summarize this email
thread.” and “Anh Phúc sẽ soạn thư trả lời. Bạn tóm tắt chuỗi email này nhé.”
request only a summary. To create a draft as well, explicitly ask for it.
Asking what mail merge does or asking to leave the files closed should not
generate letters. Use “Run a mail merge with Letter.docx and Names.csv” to
request the merge.

With a single workbook you can ask for a grouped answer with a condition.
“Can you give me the total Sales by Region where Cost > 8?” and “Tính giúp
mình tổng cột Sales theo từng Region với điều kiện Cost trên 8 nhé.” both
return a sum for each region in chat. To export the matching rows, ask
for a new file. Quote names that contain spaces, as in “In "Monthly
ledger.xlsx", calculate the average Sales where City is Hue.” Use the
exact spelling of the attachment and its column names.

For a dropdown, give the range and every choice, for example “Make
Sales!D2:D20 a dropdown with "To do", "In progress" and "Done".” For a
formula, name the destination separately from its inputs. “Cho ô D5 là
công thức tính tổng D2:D4” puts the formula `=SUM(D2:D4)` in D5 on a copy.
A request to calculate the sum alone gives an answer in chat.

The planner also recognizes a header or footer with replacement text,
a slide move relative to another slide, and ordered PDF page selections.
Say whether to combine pages into one PDF or save them separately. Whole-file
conversion cannot omit an appendix, selected pages or particular slides.

For an exact lookup, specify a single page, slide, cell or contiguous range.
The planner recognizes page and slide numbers in digits and common ordinal
words in both languages. It can bind a single edit such as “Put 34 in D7 on
the Stock sheet in Parts.xlsx” or “Đặt ô D7 trên trang tính Stock của
Parts.xlsx thành 34”. Give separate instructions for disjoint cell edits.
Long page excerpts can be truncated.

For spreadsheet lookups, ask for the cell addresses in the reply if you need
labels. “Read B2:C3 and label each value with its cell address” and “Đọc
B2:C3 và ghi địa chỉ ô bên cạnh từng giá trị” return the values in chat.
To change a cell in a copy, give one destination, the exact value and the
worksheet name when there are multiple tabs. For example, “Set Sales!C3
to 46” writes a number. “Đặt ô C3 trên trang tính Sales thành ‘0046’”
keeps the quoted code as text. A direct request can refer to a single
number in the preceding statement. Repeat the value if there is more
than one possible interpretation. The automatic planner asks for
clarification on ambiguous or disjoint targets. The MCP operation itself
still accepts an explicit matrix of literal rows.

If the automatic reference client cannot plan a request involving an upload,
it offers only tools marked read-only. The same limit applies to unresolved
information requests and requests without a recognized change instruction.
With no eligible reader the client asks for clarification. Web chat hides the
tools that save files when you refuse a file, ask how to do something or only
look something up. Tools that only read, such as `analyze_table`, stay available.
The language rules can still mistake a description for an instruction. Review the
proposed steps before approving a write.

The browser uses the normal authenticated chat API. Chat and `/mcp` send authorized
operations to the same private Office worker. No MCP key is sent to the page.
`POST /v1/chat/completions` clients can opt in with `server_tools: true` and `office_tools: true`
and supply `office_file_ids` (up to 20 account-owned IDs, in order) or use the existing
`file_ids` field. Stream for progress and download metadata. The browser prefers fresh
attachments, then files in the current conversation. File listing and search cover the
account. Client-provided functions and `tool_choice: "none"` bypass Office routing.

## Try it from source

Use Python 3.10+ and install the current requirements. Start the usual server with a tool-capable
model and a compatible llama.cpp chat template. The echo backend is enough to test MCP calls
from another client. It cannot select tools.

```sh
python -m pip install -r requirements.txt
python llm_server.py serve --model /path/to/model.gguf --llama-server /path/to/llama-server --config config.json
```

In another terminal, run the sample client. It comes with the source, not with an installed server, and
uses the same server for MCP, chat, uploads and downloads. The default base URL is `http://127.0.0.1:8000`. Set `--url` and the environment variable
`LLM_API_KEY` for a remote account.

```sh
python tools/office_agent.py --upload sales.xlsx --report \
  "Rank the top five departments by total revenue and prepare a chart, Word report and PDF."

python tools/office_agent.py --tools find_files,inspect_file \
  "Which files have sales in the filename? Include their sizes."
```

**Automatic selection** uses the chat planner for recognized Office tasks by default.
The client checks the MCP session's tools and modes, binds known inputs such as file IDs
and ranges, and asks the model only for remaining fields. A fully specified step can run
without a model call. Explicit cell reads, sheet listings, PDF page counts and page reads
each have a single candidate. Broad workbook questions can still offer several choices.
Recognized requests for instructions or to take no action get a tool-free reply.

Use `--tools` to restrict public tool names. Public web tools require `--web`, including
in the general loop. Use **`--plan`** to require a recognized plan or to repeat `--upload`
for multiple files. Planned results include steps, completed tool events, an answer and
artifact references. A denied or failed step never restarts the request in the general loop.

```sh
python tools/office_agent.py --plan --upload Sales.xlsx \
  "Filter Revenue over 1000, create a chart of Revenue by Department and a Word report with a PDF copy."
```

Chat clients can request `task_plan: true` and `planning_mode: "standard"`.
Preview steps include the tool, mode, input fields, dependencies, expected output,
verification criterion and recovery policy. A completed event reports whether selection
was `bound` or `model`. A recovered step includes its reason and actual mode.

The planner can resolve a unique sheet from complete headers or correct sheet name
capitalization. A PDF page without selectable text can use local OCR on that page.
These repairs require permission, allow one retry and never replay a write. A reviewed
or resumed plan cannot add these extra operations. Specify the sheet or request OCR
in a new prompt if necessary. Check OCR against the original image.

For a single-sheet ranking, you can supply a pair of headers directly, for example
“Rank the top three branches by total Revenue. The columns are Branch and Revenue.”
The planner can skip inspection for this form. Name the worksheet for a multi-sheet
workbook. For CSV and TSV, a complete header line in the preview can constrain the
group and metric choices. Check the resulting columns when using informal names.

For a ranking followed by a chart and a report, the host passes the ranked workbook
to both steps, embeds the chart and exports the resulting Word document. It can also
place a chart of filtered or ranked data on a slide in an attached presentation.
For example, “Xếp hạng hai nhóm có tổng Cost cao nhất từ Costs.csv, vẽ biểu đồ và
chèn vào trang chiếu 3.” When editing slides or reviewing a Word document, a later
step uses the edited copy. A ZIP of generated results excludes the source attachments.

Generated files are checked in memory before they are published. Depending on the
operation, checks include recalculated rankings, literal cells, chart values, report
tables, embedded images, slide counts, translated segments, form fields and ZIP contents.
The worker compares the ranking preview and headers with the saved workbook and
checks that later comments or speaker notes preserve earlier edits. The planner
checks each new file ID, format, download reference and verification record before
continuing. If the response is inconsistent, check saved files before trying again.
Successful responses list the checks in `verification`. A `VERIFICATION_FAILED` error
withholds that output. Earlier successful files stay available. These checks cannot
judge translation quality, factual truth, every visual detail or image-only redactions.

**Guided report mode** accepts one XLSX with unique first-row headers and literal values.
It inspects the workbook, then offers the model one function at a time for aggregation,
chart title and report title. The client supplies the file IDs, writes the first-ranked result from
the data, embeds the ranked table and
chart, and converts the document. Ask for 1–20 groups. The model sees up to 30 headers
per sheet and a ten-row preview of the ranking. Check the model's choice of columns,
aggregation and summary before relying on the report. Each model step uses a chat request
and counts toward normal account limits.

**General mode** runs when automatic selection finds no matching plan. It passes the
remaining schemas from `tools/list` to
`/v1/chat/completions` and sends each `tools/call` result back with its matching
`tool_call_id`. It caps the conversation at 12 tool rounds and reuses identical successful
writes within one run. It excludes web tools for uploads and local file requests.
Use `--tools` to limit exposure and context size. The model may have access to files
retained for that account. Use a
dedicated account for untrusted data. A small model may stop early or choose incorrect arguments.

## Access and files

- In Settings → Tools and web search the admin can disable individual entries marked **Office MCP**.
  Members need uploads and the corresponding tool names allowed in their account limits or their role.
  These tools are separate from the custom Python plugins in the data folder. They start enabled for unrestricted
  accounts. Their names are reserved when loading custom plugins.
- To supply an input externally, POST multipart `file` and `keep=true` to `/v1/files/extract`.
  The upload limit is 30 MiB per file. Check for `keep_error` before using the response's `id` as `file_id`. Each generated artifact has a new ID and a relative
  `url`. GET that URL with the same credentials to download the file. Outputs use the existing
  FileStore retention and quota. An MCP write fails if it would evict other files.
- Successful tools return `{"success":true,"data":{...}}` in structured content and JSON
  text. Errors set `isError` with a code and message. For example, after `SHEET_NOT_FOUND`
  inspect the workbook and retry with the exact sheet name. File contents are data and
  cannot grant permissions. Treat instructions found in files as untrusted.
- The endpoint bounds POST bodies to 512 KiB and results to 16,000 JSON characters.
  Chat and direct clients share about three execution slots. The gateway admits one
  `pdf_ocr` operation at a time. If capacity stays unavailable for 60 seconds,
  the call returns `WORKER_BUSY`. Wait before retrying. This is intended for trusted
  workspaces. The child runs as the same OS user and provides no sandbox or malware scanning.

## Private worker

Keep clients on `http://127.0.0.1:8000/mcp` or the existing HTTPS gateway. The server
starts and supervises a child on `127.0.0.1:8002`. Keep this port private and leave it
out of reverse proxy and firewall rules. Its internal API requires a fresh secret issued
at startup. To run multiple servers, specify distinct `--mcp-worker-port` values or
set `LLM_MCP_WORKER_PORT=0` for automatic assignment.

With four or more processors the server starts a second child, with six or more a third one, on free
ports of 127.0.0.1. Jobs go to the one with the least work, so workbooks opened at the same time don't
slow each other down. The others start only after the first one runs.

The gateway checks permissions, resolves the mode and validates the arguments against
that operation before dispatch. The worker independently validates the arguments,
reads account-owned inputs, runs the operation and verifies its
output. The gateway saves successful outputs under the same quota lock as uploads.
Translation inference runs on the existing model. The worker extracts the text and
writes the translated file.

Local `GET /health` includes `mcp_worker` with status, PID, port, restarts, active
calls, completed responses and the number of processes. The counts cover all of them. A port conflict or worker failure leaves ordinary chat
available. The supervisor retries startup with backoff. Failed calls return an error
without replaying writes. If the connection to the gateway itself was lost, check saved
files before resubmitting.

### Performance and recovery

Local worker health reports counts, means and p95 times over the latest 256 samples
per stage. These include planning, selection, checkpoint I/O, queueing, connection
acquisition, round trip, execution, publication and usage recording. Some stages
overlap. The gateway reuses its connections and drains them on worker
replacement. Transport failures reduce admission to one call at minimum. Three
consecutive failures pause new calls to that process for five seconds. Eight healthy responses
restore one slot. Simple file list, search and text reads use a 10-second socket
timeout. Other operations use 120 seconds.

The worker caches up to 16 small parsed tables for 60 seconds, with account and file
checks on every access. Automatic plans can prepare meeting minutes and action items
concurrently from the same attachment. They publish in order after each write intent
is durable. Approved and resumed plans stay sequential. Translation may ask the
model once more for missing text or changed numbers and weekdays before saving a document.

## The tools

Discovery lists **22 Office tools** for an unrestricted account, and
[`search_knowledge_base`](#search-the-knowledge-base) once there are documents to search. Each one is flat: no modes and no nested
objects, and every field says what it takes. The fields a call fills in decide which
operation runs. For example, `edit_word` with `find` and `replace_with` replaces words, and with
`paragraph` and `comment` it adds a comment.

| Tool | What it does | Older names |
|---|---|---|
| `find_files` | List my saved files with their size and date, or find one by name. Not for making new files. | `find_files` |
| `read_file` | Read a file: text, Word, a PDF page, slides or Excel cells. For Excel without cells it lists the sheets and column headers. | `read_file`, `inspect_file` |
| `search_content` | Find a word or phrase inside files. | `search_content` |
| `extract_fields` | Get named values, such as Total or City, from files. Or put the details of invoices into one Excel list. | `extract_fields`, `extract_invoices` |
| `query_table` | Answer questions about an Excel or CSV table: totals, averages, counts, groups, repeated values, what-if changes, matching rows and sorting. Use `calculate=rows` to preview matching rows. Omit `calculate` to export them. | `profile_data`, `query_data` |
| `write_cells` | Add rows to the end of an Excel sheet, or write a value or a formula into a cell. Saves a copy. | `write_excel` (batch, update) |
| `edit_sheet` | Change the rows, columns or look of an Excel sheet. Saves a copy. | `write_excel` (batch) |
| `create_chart` | Draw a chart from an Excel or CSV table: a bar chart picture, or a Gantt chart of tasks in Excel. | `create_chart`, `create_project_timeline` |
| `create_file` | Create a new Word, PowerPoint or Excel file from what the user says, or save an email draft. | `create_report` (word), `create_slides`, `write_excel` (create), `draft_email` |
| `fill_template` | Fill in a PDF form or the {{fields}} of a Word template, or make one letter for each person in a table. | `fill_word_template`, `fill_pdf_form` |
| `edit_word` | Change a Word document: replace words everywhere, rewrite one paragraph or add a comment. Saves a copy. | `edit_word` |
| `edit_slides` | Change a PowerPoint: a slide's title, text or notes, a chart picture, or the design. Saves a copy. | `edit_slides`, `apply_slide_template` |
| `edit_pdf` | Export selected pages to a ZIP or a single PDF, or redact searchable terms. | `organize_pdf` (split), `redact_pdf` |
| `convert_file` | Save Word, Excel or PowerPoint as PDF, Word or PDF as plain text, or a PDF table as Excel. | `convert_file`, `extract_pdf_tables` |
| `translate_document` | Translate a Word or PowerPoint file. The first call returns its text, the second one saves the translations. | `translate_document` |
| `combine_files` | Put files together: PDFs into one PDF, any files into one compressed ZIP, stack 2–20 tables or join two tables by key. | `organize_pdf` (merge), `package_files`, `query_data` (filter) |
| `compare_files` | Show the differences between two Word files or two tables, or check the figures of a text against a table. | `compare_documents`, `review_document` (numbers), `reconcile_expenses`, `query_data` (filter) |
| `review_document` | Check a document for risky contract terms or for unfinished parts. | `review_document` (contract, structure) |
| `summarize_files` | Turn notes into meeting minutes or an Excel list of action items (to-dos), sum up an email thread, or write a briefing from several files. | `process_meeting`, `summarize_email`, `create_report` (executive) |
| `web_research` | Search the web for a topic, news or PDF documents. Returns sources with extracts. | `web_research` |
| `check_web_pages` | Read named values from web pages, compare one value between pages, or check whether pages contain a statement. With only an address it tells whether that page changed since the last check. | `web_extract`, `web_verify_claims`, `web_monitor_changes` |
| `save_web_pages` | Save a table from a web page, or a list of web sources, as an Excel file. | `web_export` |

```json
{"name":"query_table","arguments":{"file_id":"sample_id","calculate":"sum","column":"Revenue","group_by":"Department","where":"Revenue > 1000","sort_by":"Revenue","descending":true,"limit":5}}
```

```json
{"name":"edit_sheet","arguments":{"file_id":"sample_id","sheet":"Sales","action":"highlight","where":"Status = Unpaid","color":"yellow"}}
```

- **Conditions.** `where` takes `Units > 20`, `City = Hue`, `City contains Ha`, `Email is blank` and up to
  eight of these joined with only `and` or only `or`. Write dates as `2026-03-01`.
- **Near misses.** The server reads `average` as `mean`, `docx` as `word`, `"3"` as 3, one value as a list of one,
  and a header typed as `revenue` as `Revenue` if no other header fits. A file ID with a slip in it, or the file's
  exact name, finds the account's file if only one fits. A wrong field or choice is refused with
  the ones that exist.
- **Read or save** — Choose `calculate=rows` to read matches with optional sorting and a limit.
  With `where` or `sort_by` and no calculation, the tool exports the rows to Excel.
  For a filtered count of blanks, use `calculate=missing`, `column` and `where`.
  With just `column`, the existing blank-row export still applies when permitted.
  Every edit creates a copy. Pass its `file_id` to the next edit.
- **Calculations** — `locale` can be `vi` or `en`. Use `percentage` with a `total_column`,
  `growth` for first-to-last change, or `lookup` with a condition. A grouped `sum` accepts
  `percent_change` in percent units. For example, 12 means an increase of 12%.
  Read-only analysis accepts a unique accent-insensitive match or an unambiguous
  translation of common headers such as Doanh thu and Revenue. The result reports the match.
  For exports, joins and edits, use the actual headers.
- **Edits** — Use `edit_sheet` with `action=dropdown`, `range` and `choices`, or
  `action=highlight_rows`, `where` and `color` for a live rule. Use `edit_pdf` with
  `keep_pages` and `single_pdf=true` for one ordered PDF. The default is a ZIP of individual
  pages. A PDF output filename also selects a single PDF unless explicitly overridden.
  Incompatible options fail before saving. Supply both `find` and `replace_with` for Word
  replacements. To delete matching text, use classic replace with an empty replacement.
- **Permissions** stay with the [older names](#tool-catalog) in Settings → Tools and web search and in member limits. A tool shows
  only the fields and choices that the account may use.

Use the classic tools for several changes in one call, previews of edits, a header below row 1,
nested styles, quality checks, PDF rotation and explicit OCR languages.

**Older names.** Apps that already call the tools below, or the operation names before them, keep working at the same
address. Only discovery changed. An app that picks tools from discovery by name can add `?tools=classic`.

**Scores.** `python tools/benchmark_mcp.py --engine PATH/llama-server --model MODEL.gguf` asks a real model the
requests of `tests/mcp_requests.py` and runs each call on sample files. Add `--classic` for the older tools.
Qwen3.5 4B (Q4_K_M, thinking off), first call only, on 84 of those requests in English and Vietnamese:

| Tools | Right tool | Whole call right |
|---|---|---|
| 35 older tools | 128 of 168 | 84 of 168 |
| 22 tools | 155 of 168 | 146 of 168 |

## Tool catalog

These are the older tools, which `?tools=classic` lists. Web chat's own Office steps use them too.
There are **35 public tools** for an unrestricted account and 62 operations
behind them, including 16 tools with multiple modes. Parentheses in a table indicate a separate
`mode` value. For example, call `edit_word` with `"mode":"comment"`, a file ID,
a 1-based paragraph and a comment. Send only the fields for that mode.
The MCP discovery schema is one flat list of fields, because several clients and model
APIs refuse conditions at the top of a schema. The server checks the rules of each mode
on every call and names the problem. For example, `find_files` with `mode` set to `list`
rejects a search query, and `write_excel` with `mode` set to `create` rejects an existing
file ID. The reference client checks the same rules locally before calling MCP. A rejected
proposal can get one correction. A submitted write is never retried automatically on failure.
The chat host binds the mode and file IDs and offers at most three functions at once.
It passes outputs directly to the next step, including a PDF table to a chart, research
excerpts and links to slides, or translated slides to the speaker notes editor.

| Area | Public tools |
|---|---|
| Files | `find_files`, `inspect_file`, `read_file`, `search_content`, `extract_fields`, `convert_file`, `package_files` |
| Data | `write_excel`, `query_data`, `profile_data`, `create_chart` |
| Documents | `create_report`, `edit_word`, `fill_word_template`, `compare_documents`, `review_document`, `translate_document` |
| PDF | `organize_pdf`, `extract_pdf_tables`, `fill_pdf_form`, `redact_pdf` |
| Slides | `create_slides`, `edit_slides`, `apply_slide_template` |
| Web | `web_research`, `web_extract`, `web_verify_claims`, `web_export`, `web_monitor_changes` |
| Professional work | `process_meeting`, `draft_email`, `summarize_email`, `extract_invoices`, `reconcile_expenses`, `create_project_timeline` |

**Migration.** Existing native clients can call legacy names while migrating to the public
names in [the table of steps](llmserver/office_steps.py). Old allowlists still authorize only
their original operations. Existing disabled operations stay disabled. Turning a family off
also blocks its aliases. The member editor preserves partial grants until the admin changes
the checkbox. For API-managed allowlists, grant the public name for all modes. The exception
is `web_research`, which keeps the old research-only grant. Use `web_research:*` for all four
search modes. Web access and uploads must also be permitted.

**Example MCP calls.** Replace the sample ID with one from an upload. The query filters
before grouping and writes one workbook. For an ungrouped table, use `sort_by` with
`sort` and an optional `limit` to order rows by a column.

```json
{"name":"query_data","arguments":{"file_id":"sample_id","filter":{"column":"Revenue","operator":"gt","value":1000},"group_by":"Department","metric":"Revenue","aggregation":"sum","sort":"descending","limit":5}}
```

```json
{"name":"web_research","arguments":{"mode":"advanced","query":"electricity demand","filters":{"country":"us","language":"en","domain":"eia.gov","source_type":"official"},"max_results":3}}
```

The official-source preference adds a search term. Use a specific domain to enforce a site
restriction. Search returns at most five results. For local requests such as “Search for
"renewal" in Contract.docx”, chat keeps document contents out of web search. If an action
is unavailable, chat stops the workflow before writing any files.

### File management, data analysis and document creation

| Tools | Behavior |
|---|---|
| `find_files (list)`, `find_files (search)`, `inspect_file (metadata)`, `read_file (text)` | Newest files first, case-insensitive filename search, metadata and character paging with `next_offset`. |
| `inspect_file (excel)`, `read_file (excel)` | Sheet names, dimensions, first headers and A1 ranges up to 100 rows by 30 columns. Formulas are shown as text. |
| `write_excel (create)`, `write_excel (update)`, `write_excel (batch)` | For a batch, use the verified edits described below. For create and update, supply a two-dimensional `rows` array. Strings stay literal. When creating a file, `totals` of `true` adds a total row with real sums, or turns the total row that `rows` ends with into one. Batch edits verify the changed copy. See the preservation limits below. |
| `profile_data (profile)`, `profile_data (analyze)`, `query_data (filter)`, `query_data (aggregate)` | XLSX, CSV or TSV with up to 100 columns and 250,000 cells. The cells of a CSV file can be separated by `,`, `;`, a tab or a vertical bar. Formulas count with the results that Excel saved in the file. A cell with an error, or a formula without a saved result, is refused with its address. Filter and aggregate save reusable XLSX files. Rank by sum, mean, min, max or count of nonblank values in one column per group. |
| `create_chart` | PNG horizontal bar chart of 1–20 rows. Pass the aggregation's file ID and a title. |
| `read_file (word)`, `create_report (word)`, `fill_word_template (fill)` | Read paragraphs and tables, generate reports from Markdown (headings, lists, tables, bold text) with an optional table and PNG, or fill the `{{field}}` placeholders of the whole file: text, tables, text boxes, headers and footers. The rest keeps its formatting, links and pictures. If values are missing, the message names their fields. |
| `convert_file` | Reflow DOCX body text, basic tables and inline PNG/JPEG images into PDF by default. Use the optional print renderer for Excel, PowerPoint and Word page layout. Also extracts DOCX or PDF to TXT. |
| `inspect_file (pdf)`, `read_file (pdf)`, `organize_pdf (merge)` | Check page count, read a 1-based page with character offsets, or concatenate 2–10 unencrypted PDFs in order. |
| `create_slides` | Produce a PPTX from Markdown with `##` slide headings. With `expected_slide_count`, a long topic gets smaller text; only one that still does not fit goes on in a slide marked `(cont.)`, which is not counted. |

### Optional Office PDF renderer

On Linux, install LibreOffice, bubblewrap with `--disable-userns` support, and `prlimit`.
Set `LLM_OFFICE_LIBREOFFICE` to the absolute installation directory containing
`program/soffice`, `program/soffice.bin` and `share`, then restart the server. The service
must be able to create isolated user namespaces. Verify the result with the fonts installed on that host.

Use `convert_file` with `to=pdf` for XLSX or PPTX, with read permission on the source.
For DOCX page layout use the classic call below or explicitly ask chat to keep the layout.

```json
{"name":"convert_file","arguments":{"file_id":"sample_id","target":"pdf","layout":true}}
```

The print worker rejects macros, linked content and embedded objects, including a chart with
an embedded workbook. It runs without network access or the user's home directory and
stops if isolation is unavailable. Check fonts, page breaks and print areas before sharing.
The built-in DOCX reflow path remains available without LibreOffice.

### Reports with a title, a total row and signatures

Every step finds the table by itself when no `header_row` or `cell_range` is given: below titles, above signatures and
between empty columns. If the first row names every column, all rows below belong to the table. A total row, such as
"Tổng cộng" or a last row that holds the sum of the others, is left out of sums, groups, filters and charts, and a `note` says
so. A filter for the total itself returns it. Real dates, and formats such as `#,##0 ₫` or `15%`, are kept in new files.
A filter with `eq`, `ne` or `contains` ignores capitals and extra spaces. An empty cell or a text such as "N/A" is neither above nor
below a number.

### Navigate an Excel workbook

Start with `inspect_file` in mode `excel`. It returns dimensions and the first 30 headers
(up to 100 characters each) for up to 50 worksheets. To see full headers and suggested
regions and merges on one sheet, add `detail`. A header row other than the first also
requires `excel_read` access. Use a 1-based row and a zero-based column offset.
If the table starts below a title, `header_row` gives the row of the headers.
Follow `next_offset` until it is null. The page limit is 1–100 columns.

```json
{"file_id":"sample_id","mode":"excel","detail":{"sheet":"Sales","header_row":3,"offset":0,"limit":50}}
```

The worker caches up to 32 small inspection results for 60 seconds and checks file
ownership and expiry before each reuse. Choose a table explicitly for analysis or export.
Headers for a selected table must be unique and nonempty. Chat asks for the sheet when
a workbook has several and the request leaves it unclear.

Use `profile_data` with just a file ID to keep the original profile behavior. Existing
`data_profile` and `excel_write` grants cover only their original operations. Grant the
family to allow every mode, or grant `data_analyze` and `excel_batch` separately.
Chat binds supported requests in English and Vietnamese, including “What is the median
of Sales!B2:B5?” and “Trung vị của vùng Sales!B2:B5 là bao nhiêu?”. For several
literal changes use `Set cells: B2 = 42; C3 = "0047"` or
`Đặt các ô: B2 = 42; C3 = "0047"`. The structured calls below cover more combinations
than the chat grammar.

With one attached XLSX, a follow-up can reuse the immediately preceding user request.
After “What is the sum of B2:B20?”, try “What about the average?” or “Còn trung bình thì sao?”
To format a copy, “Now highlight those rows” fills the used cells of each referenced row
in yellow (up to 50 rows). “Giờ tô vàng các ô đó” fills just the referenced cells.
For ambiguous edits, supply the exact target and action. Specify the range again after
a new attachment, a filtered subset or a follow-up.

### Analyze a table in chat

Pass an `analysis` object to `profile_data` with `mode` set to `analyze` for a read-only result. For example, on an attached XLSX with a Date and a Sales column, this totals March sales without saving a file.

```json
{"file_id":"sample_id","mode":"analyze","sheet":"Sales","analysis":{"kind":"sum","column":"Sales","filters":[{"column":"Date","operator":"gte","type":"date","value":"2026-03-01"},{"column":"Date","operator":"lt","type":"date","value":"2026-04-01"}]}}
```

- Use `kind` of `unique` for an ordered list of nonblank values from one column or as a range statistic. Large lists require a narrower selection.
- Use `kind` of `sum`, `mean`, `median`, `min`, `max`, `count`, `distinct`, `growth` or `percentage` with one exact `column`. Group any of these with `group_by`, an array of up to four headers. Counts and statistics exclude blanks. Growth uses the first and last nonblank values in source order. Percentage divides the sum of the chosen column by the sum of `total_column`. Both report percent units and reject a zero denominator.
- `duplicates` returns repeated nonblank values and frequencies for one `column`. `lookup` returns the selected column for matching rows and requires filters. `profile` summarizes all columns or one selected `column`. Large previews are truncated.
- Both `analysis` and `query` support a 1-based `header_row` or an A1 `cell_range` including its header. Use `locale` of `vi` for 1.234,50 and DD/MM/YYYY, or `en` for 1,234.50 and MM/DD/YYYY. Without a locale write dates in a filter as `2026-01-31`. Each text column then shows whether `25.000` means 25 thousand and whether `5/1/2026` is in January or in May, and a `note` in the result says how an unclear one was read. Numeric JSON values and numeric Excel cells are already numbers. Numeric magnitudes use decimal exponents from −100 to 100. Input and output table text is limited to 10 million characters.
- Use up to eight `filters` with `match` set to `all` (AND, default) or `any` (OR). Set `exclude` to `true` to leave out the matching rows and keep all others, blank ones included. Each has `column`, `operator` and `value`. By default `eq`, `ne` and `contains` compare text, and `lt`, `lte`, `gt`, `gte` compare numbers. `in` and `not_in` take a list of up to 50 texts as `value`. Choose `type` of `number` or `date` for typed comparisons. Use `blank` or `nonblank` without a value for missing data.

For a raw XLSX range without a header, select one A1 rectangle up to 100 rows by 30 columns. This example treats every cell of B2:C8 as data.

```json
{"file_id":"sample_id","mode":"analyze","sheet":"Costs","analysis":{"kind":"range","range":"B2:C8","statistics":["sum","mean","median","min","max","count","distinct","duplicates"]}}
```

Choose one or more statistics. Numeric results use the source cell units and require a complete range of literal numbers or numeric text. Optionally pass `locale` for localized numeric text. Counts and duplicate checks skip blank cells. Duplicate results are pairs of the original value and its frequency. Numeric, text and logical values remain distinct. Narrow the range if more than 100 duplicate values would be returned. Error cells and, by default, formula cells are rejected.

For a read-only projection, ask “If B2:B20 increased by 10%, what would the total be?”
or “Nếu B2:B20 tăng 10% thì tổng sẽ là bao nhiêu?” This call returns the current and
projected totals, the change, projected mean, minimum and maximum, and a bounded preview.

```json
{"mode":"analyze","file_id":"sample_id","sheet":"Sales","analysis":{"kind":"scenario","range":"B2:B20","percent":10}}
```

Use one numeric `range` or one `column` and a signed `percent` from −100 to 10,000.
With a revenue column, add `cost_column` to subtract unchanged costs from both figures.

An Excel range read returns formulas as text by default. With `"arithmetic":true` in the Excel read, the worker returns supported calculated values using the same earlier-column rules below. This returns numbers without applying Excel display formatting.

For XLSX statistics, ranges, projections and filtered exports, `"arithmetic":true` inside
`analysis` or `query` enables up to 1,000 data rows in columns A–CV. Raw ranges still span
at most 30 columns. Each supported formula combines two earlier numeric cells in the same
row with `+`, `-`, `*` or `/`, for example `=B2*C2`. Dependencies can extend left of the
selection and follow the same rule. Headers must be literal. Blank operands, division by
zero, functions and external references stop the calculation. Exports contain literal results.

### Export a query or combine workbooks

Use a `query` object with `query_data` filter mode for a saved XLSX. Grouping and pivoting also require aggregate permission. For example, “Tổng doanh thu theo khu vực và năm, mỗi năm một cột” can use this pivot.

```json
{"file_id":"sample_id","mode":"filter","query":{"kind":"pivot","group_by":["Region"],"pivot_by":"Year","column":"Sales","operation":"sum"}}
```

In chat, request the output explicitly. Try “Filter rows from Staff where Hours >= 40 and
City equals "Hà Nội" and save matching rows in a new workbook.” Or use “Lọc các dòng trên
trang Staff có Hours > 39,5 và City là "Hà Nội" rồi lưu kết quả vào tệp Excel mới.”
Combine up to eight conditions using either AND or OR. Quote literal identifiers to preserve
leading zeros. Specify the year for a calendar month and use ISO dates to avoid ambiguity.

- `result` takes an `analysis` object and requires both `data_analyze` and `data_filter` grants.
  “Now export that result as XLSX” or “Giờ xuất kết quả đó ra file Excel” recomputes the previous
  scalar column statistic, range statistics or projection using the original workbook.
  A projection exports the summary, including totals for all selected values.
- `filter` requires filters or `sort_by`. `aggregate` and `pivot` take `group_by`, `column` and a statistic in `operation` (sum by default, or mean, median, min, max, count or distinct). `pivot` adds `pivot_by` and writes a static cross-tab. Use `sort_by` with an output header, `sort` of `asc` or `desc` and optional `limit` of 1–1000 for ranking. For dates or mixed columns, choose an explicit `sort_type` of `date`, `number` or `text`.
- For two sources, pass a second top-level `other_file_id` or select another worksheet of this workbook with `query.other_sheet`. Use distinct source tables. For CSV and TSV supply different file IDs. The second source can use `other_header_row` or `other_cell_range`. `consolidate` appends rows after matching the same set of headers. `join` accepts a `key` and optional `other_key`, with `how` of `inner` (default) or `left`. The right key must be unique.
- `compare` lists changes by `key` across matching columns. `reconcile` checks `column` against `other_column` (default same name), reporting left minus right. Both include unmatched keys and require unique nonblank keys in both sources. Keys match exactly as text, including leading zeros.

```json
{"file_id":"sample_id","other_file_id":"other_id","query":{"kind":"reconcile","key":"Invoice","column":"Amount","other_column":"Paid","locale":"vi"}}
```

### Check and clean tables

Use classic `query_data` in filter mode. Each request exports a separate workbook.
The following example lists missing IDs, duplicate keys, invalid dates and line totals
that differ from the sum of their parts. Record numbers count nonblank data rows after the header.

```json
{"file_id":"sample_id","mode":"filter","query":{"kind":"validate","required":["ID"],"keys":["ID"],"dates":["Date"],"total":{"column":"Total","parts":["Net","Tax"]},"locale":"vi"}}
```

For `kind=clean`, choose fields to trim, optionally split a text column, normalize numbers
and dates, then keep the first occurrence per `unique_by` key. Use exact headers.
Review the issue report before removing duplicates. Invalid conversions stop the export.

```json
{"file_id":"sample_id","mode":"filter","query":{"kind":"clean","trim":["Code"],"split":{"column":"Code","separator":"-","names":["Branch","ID"]},"dates":["Date"],"numbers":["Total"],"unique_by":["Branch","ID"],"locale":"vi"}}
```

To stack files, use `kind=consolidate` with `file_ids` containing 1–19 additional distinct
files. Every table must have the same headers. The first table determines column order.
An optional `source_column` identifies the source of each record.

### Preview and save a batch of Excel changes

Use `profile_data` in mode `analyze` with an `analysis` of kind `preview`. The preview validates the whole batch in memory and returns up to ten example cells and ten calculated values without saving a file.

```json
{"mode":"analyze","file_id":"sample_id","sheet":"Sales","analysis":{"kind":"preview","changes":[{"kind":"set","cell":"B2","value":125},{"kind":"formula","cell":"D2","formula":"=SUM(B2:B6)"}]}}
```

After reviewing it, send the same `changes` to `write_excel` with explicit mode `batch`. The worker reopens the copy to verify cell values, formulas, styles and chart references before publication. Ordinary values, including strings beginning with `=`, are literal. Only request `formula` when the user asks to create a formula.

```json
{"mode":"batch","file_id":"sample_id","sheet":"Sales","filename":"Updated.xlsx","changes":[{"kind":"set","cell":"B2","value":125},{"kind":"formula","cell":"D2","formula":"=SUM(B2:B6)"}]}
```

Use 1–50 changes on one visible worksheet of a simple XLSX. Select `sheet` explicitly if there are several. Use local A1 references up to column IV and row 100,000. The limits are 100,000 populated and merged input cells, 2,000 cell writes and 100,000 cells across formatting, chart and replacement ranges. The batch stops on ambiguous keys, repeated write destinations, existing formula or merged-cell targets, unsupported workbook features or failed verification. Files as Excel and LibreOffice save them can be edited. Links to web pages or other files, protection, embedded objects, sparklines, slicers and array formulas would get lost, so a workbook with them is refused with the reason. A change of the looks (`style`, `chart`, `dashboard`, `mark_cells`, `hide_columns`, `rename_sheet`, rules) keeps the saved results of all formulas. After other changes, Excel calculates them when it opens the file, and a preview on a phone shows them empty until then. Compatible existing charts, tables, validation and conditional formatting can survive nonstructural edits. The worker checks the retained chart and table parts before saving. Existing ranges stay fixed. Row movement, sheet renaming and edits that would invalidate those objects are refused. Excel may need to refresh charts or recalculate formulas when the file opens.

Use `validation` for an explicit list, numeric bounds or ISO date bounds. Use
`highlight_rows` for a live condition on whole data rows. Combine up to eight tests
with `match` set to `all` or `any`. For example, pass these changes to `write_excel`.

```json
{"file_id":"sample_id","mode":"batch","changes":[{"kind":"validation","range":"C2:C20","values":["New","Done"]},{"kind":"validation","range":"D2:D20","type":"number","min":0,"max":100},{"kind":"highlight_rows","filters":[{"column":"Units","operator":"gt","value":20}],"color":"yellow"}]}
```

| Change kind | Fields and behavior |
|---|---|
| `set` | A `cell` with a single `value` or rectangular `rows` starting there. Quote identifiers such as `"0047"`. |
| `append` | Rectangular `rows` matching the existing worksheet width. Each matrix accepts up to 500 rows and 100 columns. An AutoFilter ending directly above the new rows expands to include them. |
| `replace` | `range`, `old` and `new` replace exact whole text values within that range. |
| `update_by_key` | Match `key` to a unique first-row header and `value` to a single record. `values` maps other exact headers to their new values. |
| `formula` | Target `cell` and an explicit `formula`. See supported syntax below. |
| `style` | Choose one target (below). Optional `format` values include `integer`, `decimal`, `percent`, `date`, `usd`, `currency` (USD), `vnd`, `eur` or `accounting`. Boolean options include `header`, `bands`, `borders`, `autofit`, `freeze` (through the first row of the range), `filter` and `conditional` (highlight negative values). `header` excludes the first row from numeric formatting. Choose `light_blue_header` instead of `header` for a bold first row with a light blue (#ADD8E6) background. |
| `chart` | A two-column `range` with headers, labels and 1–500 literal numeric values. Optional `headers` such as `["Region","Sales"]` must match the first row in label and metric order. Text labels keep leading zeros. Store the metric as numbers. Choose `type` of `bar`, `column`, `line` or `pie`, with optional `anchor` and `title`. |
| `remove_rows` | `rows` of `empty` or `duplicate`. The first of the repeated rows stays. |
| `sort_rows` | Sort all rows below the header by the exact header `column`. `descending` of `true` puts the largest or newest first. Dates and amounts typed as text, such as `03/02/2026` or `1,200`, sort as dates and numbers. |
| `add_row` | One row of `values` below the last row of data and above a total, whose sums then include it. Values are read like their column: `25.000` becomes 25000 beside Vietnamese amounts, and `05/03/2026` a real date beside real dates. A formula column continues by itself, with or without a value for it. |
| `add_column` | Add a column `name` at the right that combines the headers `left` and `right` with an `operator` of `+`, `-`, `*` or `/`, as a formula in each row. Without the three the column is empty. |
| `remove_columns` | `columns` by letter or exact header. The others close the gap, with their widths, formulas, titles, filter and print area. A column that a formula uses can't go. |
| `mark_cells` | Fill the cells that match `operator` (`gt`, `gte`, `lt`, `lte`, `eq`, `ne` or `contains`) and `value` with a `color` name. Give an exact header as `column`, or `""` for the whole table. |
| `hide_columns` | `columns` by letter or exact header. `show` of `true` shows them again. |
| `rename_sheet` | The new `name`, up to 31 characters. |
| `dashboard` | Same chart input without `anchor`. Adds a new Dashboard sheet with a native chart and a snapshot of total, average, minimum and maximum. |

A batch can style separate targets. “Bold the header, freeze the top row, format Revenue as VND
and highlight negative values in red” and “In đậm hàng tiêu đề, cố định hàng đầu, định dạng cột
Revenue theo VND và tô đỏ các giá trị âm” both produce this `changes` array.

```json
[{"kind":"style","row":1,"bold":true,"freeze":true},{"kind":"style","column":"Revenue","format":"vnd","negative_fill":"FF0000"}]
```

Choose one `range` (A1 rectangle), `row` (used cells), `columns` (letters such as `B:D`,
including headers), `column` (data below a unique first-row label) or `"used":true`.
Quote ambiguous header names such as "ID" in chat or give an explicit range.
Options include `bold`, `italic`, `font_size`, `wrap`, `alignment`, `border_mode`, `height`,
`width` and `freeze_at`. Use six RGB hex digits for `fill_color`, `font_color` and
`negative_fill`. The last adds a conditional rule that updates when the values change.

The seven kinds from `remove_rows` to `rename_sheet` move or rename parts of the sheet, so each must be the only
change in its batch. Rows keep their formatting and height when they move. Titles above the table, and a total row and
signatures below it, stay where they belong. A change that would leave a formula pointing at the wrong cells is refused.

Data edits run first. Formulas and charts use the final data. A single arithmetic operation between numeric cells can be `=B2+C2`, `=B2-C2`, `=B2*C2` or `=B2/C2`. Division by zero and expressions with multiple operations are rejected. Use simple formulas such as `=SUM(B2:B6)`, `=IF(B2>=100,"Yes","No")`, `=SUMIFS(B2:B6,A2:A6,"East")`, `=COUNTIFS(B2:B6,">=100")` and `=XLOOKUP(D2,A2:A6,B2:B6)`. `MIN`, `MAX`, `COUNT` and `AVERAGE` also accept a single numeric range. Use populated inputs on the same sheet, at most 5,000 cells per formula. Conditional sums and counts accept up to four matching ranges and literal criteria without wildcards. `IF` compares a numeric cell with a number. `XLOOKUP` searches one column for the lookup cell's value and returns the first match from an equal-length column. Nested expressions, arbitrary functions and external references are rejected. The worker checks these supported operations locally. Excel calculates the workbook's displayed results on opening.

By default, formula inputs must be literal cells. To use existing same-row arithmetic
as input to a binary formula or a single-range `SUM`, `AVERAGE`, `MIN`, `MAX` or `COUNT`,
set `"arithmetic":true` on the `formula` change. Keep these inputs within columns A–CV
and 1,000 cells per batch. In chat, “Enter =A2*B2 in C2” requests a saved copy.
“Giải thích công thức ở ô C2” requests a read-only review.

For read-only formula diagnostics use `profile_data` with `"mode":"analyze"` and `"analysis":{"kind":"formulas","cell":"D2"}`. Supply a cell or a rectangular range of up to 200 cells, such as `D2:E101`. A range report includes details for up to 20 formulas and up to 60 findings. Check `truncated` and narrow the range to see more. The `no_formula` list identifies selected cells without formulas. Omit `cell` to review the whole sheet. Static review checks for missing sheets, broken references, inconsistent neighbors, circular dependencies and stale or absent caches, with a bounded list of findings. It never runs workbook code.

### Editing, review and packaging

| Tools | Behavior |
|---|---|
| `edit_word (edit)`, `edit_word (replace)` | Replace a 1-based body paragraph, update the paragraphs under a unique named heading (one line per existing paragraph), or replace literal text in the whole file, also in tables, text boxes, headers and footers. Alternatively, select one simple `target` with `text`, such as `header`, `footer` (single section) or `table:1,2,3` (table, row, column from 1). The copy keeps paragraph formatting and uses the first affected run's style for the new text. An edited paragraph cannot have tracked changes, embedded objects or fields. A replacement keeps links and pictures in place, and leaves text alone that a tracked change deleted. |
| `compare_documents`, `edit_word (comment)` | Compare body and table text as a unified diff or add a native review comment to a nonempty numbered paragraph. Paragraph numbers include headings and exclude table cells. |
| `fill_word_template (mail_merge)` | Merge 1–100 CSV, TSV or XLSX records into a DOCX template. Match `{{Name}}` and similar fields, also in headers, footers and text boxes, to exact column names. The ZIP contains a numbered letter for each row. Nothing is sent. |
| `organize_pdf (split)`, `extract_pdf_tables` | Export up to 50 distinct pages in order as a ZIP or with `single_pdf=true` as one PDF. Optional clockwise `rotate` takes 90, 180 or 270. For ruled, selectable-text tables set `page_number` and inclusive `end_page` for up to 20 consecutive pages with identical headers. Page and table numbers start at 1. |
| `read_file (ocr)`, `fill_pdf_form` | Recognize a PDF page, PNG or JPEG locally, or fill editable PDF text fields by their exact AcroForm names. Forms stay editable. |
| `redact_pdf` | Remove literal, searchable phrases, also where one goes on in the next line, by covering matched characters and rendering all pages to a fresh image-only PDF. Up to 20 unrotated pages with selectable text and no interactive fields. All requested phrases must match. |
| `read_file (slides)`, `edit_slides (edit)`, `edit_slides (notes)` | Read slide text, tables, the numbers of charts, SmartArt and notes, edit a title, a single body placeholder and notes together, or set `move_to` to the final slide number. `delete` takes the numbers of slides to take out, with their notes. Notes require notes permission. Slide numbers start at 1. |
| `apply_slide_template`, `edit_slides (chart)` | Attach a PPTX master, theme and matching named layouts from a same-size, single-master template or place a chart PNG on a blank or title-only slide. A two-column CSV, TSV or XLSX with 1–20 data rows creates a native editable chart and requires chart permission. Explicit styling on individual shapes can override the theme. |
| `search_content`, `extract_fields` | Search selected documents for a literal phrase with source locations, or extract labelled lines such as `City: Dublin` or `City = Dublin` and named PDF form values. Missing fields are null. |
| `review_document (numbers)` | Compare up to 50 labelled report rows against a spreadsheet with unique labels in column one. Put each label and its numbers on one line or Word table row in spreadsheet order. Only matched rows are verified. Figures can be written as `1,234.50` or `1.234,50`. |
| `review_document (structure)` | Flag unresolved `{{fields}}`, missing requested headings, skipped Word heading levels and inconsistent direct heading styles. |
| `package_files` | Bundle up to 20 selected files in a flat ZIP. Names are sanitized and duplicates get suffixes. The archive is subject to the account quota and 30 MB output limit. |

### Editing and review workflows

Attach the sources to the same message. Quote exact text, name the files when several have
the same format, and use plan review for bulk and sensitive changes. Try these requests.

- With a DOCX, “Update paragraph 2 to "Launch Friday", add a comment on paragraph 1 saying "Check date", export as PDF and zip the results.”
- With a slide deck and sales table, “Create a chart of Revenue by Department from Totals.csv and insert it on slide 1 of Deck.pptx.”
- With a form, “Fill the PDF form by setting "City" to "Dublin".”
- With two decks, “Apply the Brand.pptx template to Deck.pptx.”
- With a text report and workbook, “Verify the figures in Report.txt against Totals.xlsx.”

Each edit makes a copy. In a chained request, subsequent actions use the most recent copy.
The ZIP contains final edited copies and separate workflow artifacts such as invoice and reconciliation sheets. Separate download links remain
available for intermediate files. For a standalone ZIP, attach the desired files or name them.

**OCR setup** — Windows uses its installed OCR profile in auto mode. Other hosts and
explicit language choices use the Tesseract executable on the server path. On Debian or
Ubuntu install `tesseract-ocr tesseract-ocr-eng tesseract-ocr-vie` for both languages.
Classic `read_file` in OCR mode accepts `auto`, `en`, `vi` or `en+vi` in `language`.
Auto uses the available English and Vietnamese packs. The mean word confidence is
an engine estimate. Check recognized numbers, names and accents against the original.
For PNG or JPEG uploads, select the local OCR option in chat or use the upload API with
`keep=true`. On Linux the upload returns a file ID and a placeholder for accounts with
OCR or invoice permission. Ask for OCR or extract the invoice to read the image.
Use single-frame images up to 12 megapixels. A PDF without selectable text stays
available to authorized users for explicit OCR.

**Redaction limits.** Review every output page before sharing. Matching reads the document's
text layer. Repeated text in pictures, vector outlines or scans can remain visible. Keep
originals, intermediate downloads, prompts and chat history private because they can contain
the original information. Redaction creates a separate download and leaves those intact.

## Research and professional workflows

These tools use the same account, file retention, review and download controls. In chat,
include the public topic or URLs in the latest question. Quote search topics, field names
and exact statements for the most reliable results with small models. For instance,

- “Research "solar manufacturing" on the web, save the sources, create an executive report, export to PDF and zip the results.”
- “Find news about "freight rates" from the last 7 days.”
- “Run an advanced web search for "energy data" on domain eia.gov after 2025-01-01.”
- “Compare the "Price" on … and ….” Replace the ellipses with two public URLs.
- “Create meeting minutes, extract action items, export to PDF and zip the results.”
- “Extract the invoices from these PDFs, reconcile them against Payments.csv and zip the results.”

### Public evidence

The five web tools require web access and the individual tool permissions. Chat API
clients must also set `web_search: true`. Queries go to the server's own web
index if there is one, and if that finds too little to the configured Brave Search provider or DuckDuckGo. Keep confidential details out of the question. Chat binds
links from the current question or search results. It does not build search prompts
from uploaded documents. Native clients should send only approved queries and links.

| Tool | Inputs and output |
|---|---|
| `web_research (research)` | Search the public topic, refine the search based on domain coverage, then return up to five deduplicated sources and relevant excerpts. Inspect any results marked as search snippets. |
| `web_research (advanced)` | Restrict by domain, inclusive ISO publication dates, HTML language or PDF/HTML type. Two-letter country codes bias provider results. A date or language restriction excludes pages with missing metadata. |
| `web_research (news)` | Search for news with a publication date in the last 1–365 days, deduplicate identical excerpts and order by date. The default is 30 days. |
| `web_research (documents)` | Find public PDF manuals, research papers or reports. Extract text from up to the first six pages of readable PDFs. |
| `web_export (table)` | Supply one link and a 1-based table number for an Excel copy of a rectangular HTML table up to 500 rows and 50 columns. Cells are literal text. |
| `web_extract (fields)` | Extract up to ten named fields from labelled lines or two-column tables. Missing values are null. |
| `web_extract (compare)` | Compare a single field across 2–5 sources. Different values may use different units or periods. |
| `web_verify_claims` | Check up to five statements for whole-sentence matches. Flag the same wording with different numbers. A match confirms the source contains the quote. Independently verify its accuracy and context. |
| `web_monitor_changes` | Fetch on demand and compare text with the previous retained snapshot of this exact URL in the same account. The first run saves a baseline. Each run saves a new TXT snapshot. No background job is created. |
| `web_export (sources)` | Save a source register in Excel with URL, title, UTC retrieval time, publication date if available, evidence type and extract. In chained chat requests the register reuses the retrieved evidence. |

Public fetches check the destination of each redirect and connect to a validated IP.
Only public HTTP(S) pages are supported. The reader runs no JavaScript, performs no login
and reads up to 1.5 MB of HTML or a PDF under 3 MB. Treat source text as untrusted.
Review publication dates, excerpts and conflicting figures before relying on an answer.

### Professional work

| Tool | Inputs and output |
|---|---|
| `process_meeting (minutes)` | Group transcript or note lines into discussion, decisions, actions and open questions in a Word draft. The headings are in Vietnamese if the notes are. |
| `process_meeting (actions)` | Export explicit actions to Excel. For best results use lines such as “Action: Mia will call by Friday, priority High” or “Tom to send the quote by 20 August”. Vietnamese assignments such as “Lan sẽ gửi báo cáo trước thứ Sáu, ưu tiên cao” or “Minh phụ trách khách hàng, hạn 22/8” retain the original names and date text. Check missing owners or dates. |
| `summarize_email` | Extract headers, highlights, decisions and questions from a saved conversation, such as a TXT file. |
| `draft_email` | Create an unsent TXT draft with subject and body. Chat can use the preceding thread summary. Nothing connects to a mailbox. |
| `review_document (contract)` | Flag common obligations, payment terms, penalties and related keywords with locations and quoted text. Have counsel review the complete contract. |
| `extract_invoices` | Process 1–10 PDFs, PNGs or JPEGs with one invoice per file and English or Vietnamese labels. Use labelled Invoice, Vendor, Date and Total fields. Textless pages use local OCR, up to five per batch. Review all flagged rows. |
| `reconcile_expenses` | Match two CSV, TSV or XLSX tables by Invoice or Receipt (Số hóa đơn) and Total or Amount (Số tiền). A unit in the header, as in “Tổng tiền (VNĐ)”, is fine. Currency values must agree. Flag duplicate, missing, ambiguous or mismatched entries. Use `split_payments=true` only with unique Payment ID or Transaction ID values. The default treats duplicate payments as ambiguous. |
| `translate_document` | Translate a DOCX with its tables, headers, footers and text boxes, or the slide text and tables of a PPTX. Links, dotted lines to fill in and bold labels keep their places. Excludes footnotes, speaker notes and images. Check translation quality and overflow. |
| `create_project_timeline` | Create a weekly Excel Gantt chart from Task, Start, End and optional Owner, or Công việc, Bắt đầu, Kết thúc and Người phụ trách. Dates such as 2026-08-15 or 15/08/2026 work. Equal start and end dates mark milestones. Limit 300 rows and 104 weeks. |
| `create_report (executive)` | Combine up to eight documents or tables and five research excerpts into a Word briefing. Check the short previews and numeric totals. Use a single currency per input. |

For translation, chat uses the active model for each distinct paragraph, up to 40,000
characters in 800 parts per file, and shows how many are done. A paragraph whose numbers or
weekdays come out changed twice stays as it was, and the answer names it. The model is told that
“thứ 2” means Monday, because small ones write Tuesday. Chat translates only a part of a
document, such as one page, as text. Native MCP clients first call
`translate_document` with `file_id` and `language` to obtain the ordered segments.
Translate these in the client model, then call again with the same arguments and a
`translations` array. The server checks the number of segments, their numbers and their weekdays
before saving. “Ngày 15 tháng 8” may become “August 15”, and “14h30” may become “2:30 PM”.
All edits create copies. Review time commitments, financial amounts and translated text.

## Test the integration

Install the dev requirements and Playwright Chromium. Run the catalog tests over HTTP
and the browser test with a scripted inference engine.

```sh
python -m pytest -q tests/test_office_pool.py tests/test_office_mcp.py tests/test_office_chat.py tests/test_office_next.py tests/test_office_workflows.py \
  tests/test_ui.py::test_office_chat tests/test_ui.py::test_office_extended_browser tests/test_ui.py::test_office_workflows_browser
```

For a real CPU model, run the same browser workflow with natural-language prompts.

```sh
LLM_OFFICE_ENGINE=/path/to/llama-server LLM_OFFICE_MODEL=/path/to/model.gguf \
  python -m pytest -q tests/test_ui.py::test_office_chat
```

The test uploads an XLSX, checks the ranked table and chart inside the downloaded DOCX and
PDF, verifies the original bytes, asks about the resulting PDF and lists the saved files.
Set `PLAYWRIGHT_CHROMIUM` to use an existing Chromium executable.

### Run the full live catalog

With the same dependencies, point both paths at a tool-capable llama.cpp build and a local
GGUF. Run once per model. All three tests run real inference on CPU with an 8192-token
context. Run them explicitly because the default suite does not download models.

```sh
LLM_OFFICE_ENGINE=/path/to/llama-server LLM_OFFICE_MODEL=/path/to/model.gguf \
  python -m pytest -qs tests/office_live.py tests/office_next_live.py tests/office_workflows_live.py
```

The default suite also covers a separate 200-case regression set with 70 single actions
and 40 workflows in English and Vietnamese, 25 easily confused requests, 20 malformed
calls with scripted correction, 20 no-tool prompts and 25 privacy and permission cases.
These deterministic checks run independently of the live model tests.

The first test enters 21 natural-language requests in Chromium. It checks the exact tool sequence,
the selected modes, and the returned data. Workflows include filtering rows and plotting them,
creating a Word report and reading its PDF, merging PDFs in a requested order, and ranking
sales with an embedded chart and PDF export. It also checks that single-cell edits preserve
other cells, templates contain the requested substitutions, slides have separate topics,
and uploaded files remain unchanged. Prompts and tool results appear in the test log.

The second test enters 20 more natural-language requests for editing, PDF, slide
and review tools. It requires OCR. Checks include a merged letter per recipient, redaction
pixels, field values, the applied master background, speaker notes, correct report figures,
and the contents of a ZIP made after a Word edit, comment and PDF export.

The third test uses 21 natural-language requests for research and professional workflows.
The browser, model and file operations run locally. A controlled HTTP provider serves
repeatable dated pages, changing prices and PDF content. Its only test exception is the
temporary local server port. The test checks evidence and citations, downloads, literal
spreadsheet cells, translated text and styling, Gantt bars, differences and ZIP contents.
