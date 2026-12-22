# Office MCP

The server accepts MCP Streamable HTTP POSTs at `/mcp` on the same host and port as chat.
Use a native MCP client with a bearer API key belonging to the intended account. Use HTTPS
remotely. A direct, trusted loopback connection without credentials runs as the local admin.
Browser origins and cookie-only remote sessions cannot use this endpoint. Each request is
stateless and rechecks account and tool permissions.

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

The chat host recognizes common English and Vietnamese requests, narrows the available
actions by file format and account permissions, and asks the model for one native call at a
time. This keeps prompts small. The host binds file IDs, explicit ranges and supported
ranking constraints and validates the remaining arguments. It offers one correction for a
malformed call. A report passes real output IDs from one step to the next. Other requests
use the existing chat tools. This covers specific workflows and individual actions.
For more complex combinations, ask for one step at a time. Document reads can cover just
one page or excerpt. The model can still choose an incorrect argument or miss an intent.

The browser uses the normal authenticated chat API. The host invokes the same registered
Office functions and validators as `/mcp` in-process. No MCP key is sent to the page.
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

In another terminal, run the reference client. It uses the same server for MCP, chat, uploads and
downloads. The default base URL is `http://127.0.0.1:8000`. Set `--url` and the environment variable
`LLM_API_KEY` for a remote account.

```sh
python -m llmserver.office_agent --upload sales.xlsx --report \
  "Rank the top five departments by total revenue and prepare a chart, Word report and PDF."

python -m llmserver.office_agent --tools file_search,file_info \
  "Which files have sales in the filename? Include their sizes."
```

**Guided report mode** accepts one XLSX with unique first-row headers and literal values.
It inspects the workbook, then offers the model one function at a time for aggregation,
chart title and report title. The client supplies the file IDs, writes the first-ranked result from
the data, embeds the ranked table and
chart, and converts the document. Ask for 1–20 groups. The model sees up to 30 headers
per sheet and a ten-row preview of the ranking. Check the model's choice of columns,
aggregation and summary before relying on the report. Each model step uses a chat request
and counts toward normal account limits.

**General mode** discovers tools from `tools/list`, passes their schemas to
`/v1/chat/completions` and sends each `tools/call` result back with its matching
`tool_call_id`. It caps the conversation at 12 tool rounds and reuses identical successful
writes within one run. Use `--tools` to limit exposure and context size. With no subset, the
model can request any available MCP tool and read files retained for that account. Use a
dedicated account for untrusted data. A small model may stop early or choose incorrect arguments.

## Access and files

- In Settings → Tools the admin can disable individual entries marked **Office MCP**.
  Members need uploads and the corresponding tool names allowed in their account limits.
  These tools are separate from the in-process chat plugins. They start enabled for unrestricted
  accounts. Their names are reserved when loading custom plugins.
- To supply an input externally, POST multipart `file` and `keep=true` to `/v1/files/extract`.
  Use the response's `id` as `file_id`. Each generated artifact has a new ID and a relative
  `url`. GET that URL with the same credentials to download the file. Outputs use the existing
  FileStore retention and quota. An MCP write fails if it would evict other files.
- Successful tools return `{"success":true,"data":{...}}` in structured content and JSON
  text. Errors set `isError` with a code and message. For example, after `SHEET_NOT_FOUND`
  inspect the workbook and retry with the exact sheet name. File contents are data and
  cannot grant permissions. Treat instructions found in files as untrusted.
- The endpoint bounds POST bodies to 512 KiB, results to 16,000 JSON characters and concurrent
  file operations to three per server process. File parsing runs in-process. This is intended
  for trusted workspaces and does not provide OS-level isolation or malware scanning.

## Tool catalog

| Tools | Behavior |
|---|---|
| `file_list`, `file_search`, `file_info`, `file_read_text` | Newest files first, case-insensitive filename search, metadata and character paging with `next_offset`. |
| `excel_inspect`, `excel_read` | Sheet names, dimensions, first headers and A1 ranges up to 100 rows by 30 columns. Formulas are shown as text. |
| `excel_create`, `excel_write` | Supply a two-dimensional `rows` array. Strings stay literal. Edits produce a copy for simple worksheets. Advanced workbook features may be lost. |
| `data_profile`, `data_filter`, `data_aggregate` | XLSX, CSV or TSV with up to 100 columns and 250,000 cells. Analysis rejects formulas and errors. Filter and aggregate save reusable XLSX files. Rank by sum, mean, min, max or count of nonblank values in one column per group. |
| `chart_create` | PNG horizontal bar chart of 1–20 rows. Pass the aggregation's file ID and a title. |
| `word_read`, `word_create`, `word_apply_template` | Read paragraphs and tables, generate reports with an optional table and PNG, or fill `{{field}}` placeholders in body paragraphs and tables. Replacement resets inline formatting in changed paragraphs. |
| `file_convert` | Reflow DOCX body text, basic tables and inline PNG/JPEG images into PDF. Complex layouts, headers, footers and exact pagination are unsupported. Also extracts DOCX or PDF to TXT. |
| `pdf_inspect`, `pdf_read`, `pdf_merge` | Check page count, read a 1-based page with character offsets, or concatenate 2–10 unencrypted PDFs in order. |
| `ppt_create` | Produce a PPTX from Markdown with `##` slide headings. |

## Test the integration

Install the dev requirements and Playwright Chromium. Run the catalog tests over HTTP
and the browser test with a scripted inference engine.

```sh
python -m pytest -q tests/test_office_mcp.py tests/test_office_chat.py tests/test_ui.py::test_office_chat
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
GGUF. Run once per model. This explicit test always uses real inference on CPU and needs
an 8192-token context. It is separate from the default suite so CI needs no model downloads.

```sh
LLM_OFFICE_ENGINE=/path/to/llama-server LLM_OFFICE_MODEL=/path/to/model.gguf \
  python -m pytest -qs tests/office_live.py
```

The test enters 17 natural-language requests in Chromium. It checks the exact tool sequence,
all 20 tool names, and the returned data. Workflows include filtering rows and plotting them,
creating a Word report and reading its PDF, merging PDFs in a requested order, and ranking
sales with an embedded chart and PDF export. It also checks that single-cell edits preserve
other cells, templates contain the requested substitutions, slides have separate topics,
and uploaded files remain unchanged. Prompts and tool results appear in the test log.
