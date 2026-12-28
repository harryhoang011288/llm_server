# Access and data safety

Before editing, name the operation, caller, resource owner and expected result. Trace one allowed
request and one refusal from the entry point to the actual read, write or tool invocation.
Use `make_server` and synthetic accounts from [tests/conftest.py](../../../../tests/conftest.py).
The fixture's local client has administrator privileges. Use `s.remote()` and `s.login(...)` for
remote visitors and members, and a remote client with a test key for applications.

## Changing an endpoint

1. Check [api_guard.py](../../../../llmserver/api_guard.py). `one_address()` maps many
   `/app/v1/*` paths to `/api/*` before authorization. Register a shared endpoint once and
   test both spellings. Add a genuinely page-only route to the exceptions in `SECOND_SPELLING`.
2. Protect admin operations with an appropriate `ADMIN_PATHS` prefix. API keys cannot administer
   the server, even when owned by an admin. For member routes, record the method and path in
   `EVERYBODY` in `tests/test_access.py`. That test inventory alone grants no protection.
3. Check `scopes.allowed()` for the route and `scopes.check_features()` for generation options.
   Omitted scopes preserve legacy access. An empty list grants no scopes. Verify a restricted
   key cannot reach a denied feature via another API, tool discovery or MCP invocation.
4. Enforce the account's effective `limits` where the operation runs. For delegated management,
   match `roles.MANAGES` and `api_guard.MANAGER_PATHS`, then check the particular role or
   collection in the handler. Test an allowed target and an out-of-scope target.
5. Record admin mutations in `audit.ACTIONS` by method and route template. Use `audit.READS`
   for checks that change nothing. Set `request.state.about` to a safe identifier or `None`
   for a no-op. Keep request bodies, keys, session cookies and passwords out of logs and reports.

## Boundaries to preserve

- **Local access.** Keep `Auth.is_local()` in `llmserver/accounts.py` responsible for loopback,
  forwarding, Host, Origin and Fetch Metadata checks. The proxy socket determines `proxied()`.
  Requests on that socket never inherit local trust. Keep GET and HEAD free of mutations.
- **Sessions.** Exercise forced password changes, sign-out and revocation after a password
  change or disable. Preserve secure cookies over HTTPS and persisted sign-in lockouts.
- **Private data.** Derive the owner from the authenticated account. With a second account,
  check listing, retrieval, tool input and deletion. Keep collection permissions on knowledge
  searches and citations. Keep `api_files.py` downloads as attachments with `nosniff`, sandbox
  CSP and private, no-store caching. Respect `tool_files.FileStore` expiry and quota.
- **Web.** Use `websearch.safe_get()` for untrusted URLs. Preserve public DNS checks, pinned
  connections and redirect validation. Reserve `LLM_FETCH_ALLOW_PRIVATE` for isolated tests.
  Limit `read_url` to user-supplied links. Respect robots.txt, site refusals and crawl delays.
- **SQL and plugins.** Keep database queries behind `sql_server.Session.rows()` with SELECT,
  catalog identifiers and bound values. Keep database results out of web queries. Only load
  trusted plugins. Disposable workers still have the service account's privileges.

## Choose targeted checks

Run from the repository root, adding the relevant files below to the first command.

```bash
python -m pytest -q tests/test_access.py tests/test_auth.py tests/test_second_step.py
```

| Change | Additional files in `tests/` |
|---|---|
| Proxy or role delegation | `test_server_mode.py`, `test_roles.py`, `test_role_managers.py` |
| Keys and limits | `test_key_usage.py`, `test_quota.py` |
| Office, files and MCP | `test_office_authorization.py`, `test_office_tools.py`, `test_knowledge_mcp.py` |
| Web, plugins or SQL | `test_search_models_kb.py`, `test_web_search.py`, `test_tools.py`, `test_sql_server.py` |

Assert that denied requests leave protected data unchanged and never start the denied operation.
