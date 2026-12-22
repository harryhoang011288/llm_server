# Office MCP

The server accepts MCP Streamable HTTP POSTs at `/mcp` on the same host and port as chat.
Use a native MCP client with a bearer API key belonging to the intended account. Use HTTPS
remotely. A direct, trusted loopback connection without credentials runs as the local admin.
Browser origins and cookie-only remote sessions cannot use this endpoint. Each request is
stateless and rechecks account and tool permissions.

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

Run `python -m pytest -q tests/test_office_mcp.py` with the dev requirements. Tests use the
official MCP client over real HTTP, a scripted inference backend, and independent readback
of the generated Office and PDF files. The example above exercises a live model separately.
