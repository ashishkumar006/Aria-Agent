# Aria — Skills & Tools Inventory

Generated from the live registry (`skills.py` `_TOOL_CATALOG`, 136 tools) and
`agent_config.yaml` (`tools_allowed` per skill). Parameter column: `*` = required.

How grants work: a grant is four layers — MCP registration (`mcp_tools/`),
catalog entry (`skills._TOOL_CATALOG`), per-skill `tools_allowed` in
`agent_config.yaml`, and the calling context that actually offers the payload
(`tool_payload`). A tool missing any layer is unreachable.

## action

- **Prompt:** `prompts/action.md`
- **Description:** Executes real-world actions on the user's behalf: send a Telegram
message, send an email, or create a Google Calendar event.
Also has web + time + currency tools for context.
Returns a structured confirmation of what was done. Pair with a
formatter node to render the result to the user.

- **Temperature:** 0.2 · **Max tokens:** 1500
- **Tools (74):**

| Tool | Parameters (* = required) | What it does |
|---|---|---|
| `send_telegram` | chat_id*:string, message*:string, document:string, filename:string | Send a text message to a Telegram chat via the gateway, optionally attaching a file from the user's Documents (as a Telegram document). |
| `send_email` | to*:string, subject*:string, body*:string, document:string, documents:array, filename:string | Send an email via the gateway Gmail adaptor, OAuth (no SMTP / app password); gmail.send scope, gateway-owned credential.  `document` ATTACHES A FILE — a document id (doc-...), an `art:` artifact handle, or a sandbox path |
| `gmail_refresh_token` | write_env:boolean | Renew the gateway Gmail OAuth token (gateway-owned refresh triple). Call this if send_email or gmail_query returns a 401/expired error. |
| `create_calendar_event` | summary*:string, start*:string, end*:string, description:string, location:string, timezone:string | Create a Google Calendar event via the gateway (gateway-owned OAuth credential). |
| `calendar_refresh_token` | write_env:boolean | Renew the gateway Google Calendar OAuth token (gateway-owned refresh triple). Call it if create_calendar_event returns an expired-token error. |
| `calendar_query` | time_min:string, time_max:string, max_results:integer | List Google Calendar events, read-only (defaults now -> +7 days; RFC3339 bounds). |
| `gmail_query` | api_method*:string, query*:string, max_results:integer | Read Gmail via the gateway adaptor (OAuth); api_method 'list' returns message ids, 'read' returns sender/subject/date/snippet. Gateway-owned credential. |
| `gmail_profile` |  | Gmail: the signed-in account (email address, message/thread counts). |
| `github_query` | api_method*:string, owner:string, repo:string, issue_number:integer, title:string, body:string, state:string | GitHub via the gateway (gateway-owned token). api_method: list_issues, get_issue, create_issue, list_repos, search_code. |
| `slack_message` | channel*:string, text*:string | Post a message to a Slack channel via the gateway (gateway-owned bot credential, chat:write scope). |
| `slack_refresh_token` |  | Renew the gateway Slack token (gateway-owned refresh triple). Only needed when the Slack app has token rotation ON (12h expiry); call it if slack_message returns token_expired. |
| `slack_history` | channel*:string, limit:integer | Read recent messages from a Slack channel, read-only (channel ID, bot must be a member). |
| `zoho_mail_send` | to*:string, subject*:string, body*:string, document:string, documents:array, filename:string, mail_format:string | Send an email via Zoho Mail (gateway-owned OAuth). `document`/`documents` attach file(s) — any type. Use for 'email the report' / 'email the package'. |
| `zoho_mail_query` | api_method*:string, query*:string, max_results:integer | Read Zoho Mail via the gateway (OAuth); api_method 'list' returns message summaries + ids, 'read' returns one message's content. |
| `zoho_mail_profile` |  | Zoho Mail: the connected mailbox (email, account id, folder count). Answers 'which Zoho account is connected?'. |
| `zoho_mail_folders` |  | List the Zoho Mailbox folders (Inbox, Sent, Drafts, custom). |
| `zoho_mail_refresh_token` | write_env:boolean | Renew the gateway Zoho Mail OAuth token. Call this if zoho_mail_send / zoho_mail_query returns a 401/expired error. |
| `zoho_mail_reply` | message_id*:string, body*:string, to:string, subject:string | Reply to a Zoho Mail message. If to/subject are omitted they are read from the original (a Re: subject is added). |
| `zoho_mail_mark` | message_id*:string, mode:string | Mark a Zoho Mail message read or unread. mode = read | unread. |
| `zoho_mail_move` | message_id*:string, dest_folder_id*:string | Move a Zoho Mail message to a folder (id from zoho_mail_folders). |
| `zoho_mail_delete` | message_id*:string | Move a Zoho Mail message to Trash (recoverable). |
| `ntfy_send` | topic*:string, message*:string, title:string | Push a notification to an ntfy topic (free phone push, keyless). Use for instant alerts / approve-deny prompts. |
| `ntfy_history` | topic*:string, since:string, max_results:integer | Read recent messages posted to an ntfy topic (poll). since = message id / duration / timestamp; empty = latest. |
| `zoho_cliq_message` | target*:string, text*:string | Post a message to a Zoho Cliq bot/channel (free team chat). `target` is the bot/channel unique name. |
| `bluesky_post` | text*:string | Post to Bluesky (AT Protocol) as the configured account (text, <=300 chars). |
| `mastodon_post` | text*:string, visibility:string | Post a status to the configured Mastodon instance. visibility: public/unlisted/private/direct. |
| `google_chat_message` | text*:string | Post a message to the configured Google Chat space (Workspace). |
| `zoho_calendar_list_calendars` |  | List the Zoho Calendar calendars (id + name) on the connected account (shares the Zoho Mail OAuth). |
| `zoho_calendar_list_events` | calendar_id:string, max_results:integer | List upcoming events from a Zoho Calendar (default primary). |
| `discord_message` | channel*:string, text*:string | Post a message to a Discord channel via the gateway (gateway-owned bot token). Channel is a channel id; the bot must be invited with Send Messages permission. |
| `notion_query` | api_method*:string, page_id:string, database_id:string, title:string, body:string | Notion via the gateway (gateway-owned credential). api_method: list_pages, get_page, create_page, query_database, append_text. |
| `web_search` | query*:string, max_results:integer | Search the web (gateway chain: Tavily, optional Brave, DuckDuckGo, Marginalia). Hard-capped at 5 results. |
| `fetch_url` | url*:string, timeout:integer, refresh:boolean | Fetch clean markdown from a URL (trafilatura extraction). 7-day cache; pass refresh=true to bypass. |
| `search_knowledge` | query*:string, k:integer | Vector search over the agent's indexed knowledge base. |
| `read_document` | doc_id*:string, start_chunk:integer, count:integer | Read an indexed document in document order, chunk by chunk, with the full text of each chunk. Use it when the document itself is the subject - summarising it, walking its sections, checking an early claim against the end |
| `read_artifact` | artifact_id*:string, offset:integer, limit:integer | Read the full text of an upstream result that was too large to inline. INPUTS shows large results as an `artifact` handle with a short preview; call this with that handle to get the whole thing when you need the detail.  |
| `schedule_task` | query*:string, when*:string, conversation_id:string, channel:string, lead_s:string, lead_message:string, message:string, wait_for_ack:boolean, snooze_s:string, ack_timeout_s:string, max_follow_ups:integer | Schedule a task/reminder to run at a future time, and optionally notify the user over a chat channel — including BEFORE it runs.  `when` accepts natural language ('in 1h', 'tomorrow 9am', 'daily@09:00') or an ISO datetim |
| `list_scheduled` |  | List all scheduled tasks/reminders with their ids, run times, and status. |
| `cancel_scheduled` | schedule_id*:string | Cancel a previously scheduled task by its id (from list_scheduled). |
| `enable_scheduled` | schedule_id*:string, enabled:boolean | Turn a scheduled task back on, or off, without deleting it. Use this when the user says a reminder is 'disabled' or 'greyed out', or asks you to enable it - scheduling the same thing again creates a DUPLICATE row and lea |
| `schedule_self` | goal*:string, when:string, email_from:string, context:string, interim:string, conversation_id:string, every_s:integer | Continue a goal in a FUTURE turn of yourself — end this turn now and be woken later with the goal AND what you already did. This is how you hand a task to your future self.  Give EXACTLY ONE trigger: - `when`: a time ('i |
| `list_channels` |  | Chat channels a notification can be delivered on, and what each needs. Read from the gateway, so it cannot drift from what actually works. Each entry reports whether the gateway holds a credential ('configured'), what ki |
| `check_channel` | channel*:string | Verify whether a chat channel's credential still works. Separate from list_channels on purpose: that reports what is configured, this reports whether the credential is still accepted. Use it when a scheduled notification |
| `save_as_document` | path*:string, filename:string | Save a file you already produced into the user's Documents section, where it is listed and indexed for search. Use it when the user says 'save that to my docs', 'keep this for later', or 'put it in my documents'. `path`  |
| `whats_new` | since:string, surfaces:string, conversation_id:string, limit:integer | What has changed since a given moment: documents, memory, runs, apps and produced artifacts, as a bounded index of pointers plus one line each — never file contents. Use it for questions about CHANGE ('what did the user  |
| `schedule_wake` | reason*:string, every:string, surface:string, match:string, conversation_id:string | Arm your own next wake-up: a cheap repeated look that reports back into this conversation only when the thing you named has changed. Use it when the work depends on something that has not happened yet — a reply that has  |
| `load_tool_bundle` | bundle_id*:string | Load a channel's tool schemas into THIS run. Call this first when the task needs a channel; the schemas are appended and callable on the next step. Bundles: bluesky, calendar, discord, github, gmail, google_chat, mastodo |
| `github_get_user` |  | GitHub: the authenticated user (login, id, name, public_repos). |
| `github_list_repos` | limit:integer | GitHub: the authenticated user's repositories. |
| `github_get_repo` | owner*:string, repo*:string | GitHub: repository metadata (description, default_branch, open_issues). |
| `github_read_file` | owner*:string, repo*:string, path*:string, ref:string | GitHub: read a file's text and blob sha from a repository. |
| `github_list_issues` | owner*:string, repo*:string, state:string, limit:integer | GitHub: list issues (pull requests excluded). |
| `github_create_issue` | owner*:string, repo*:string, title*:string, body:string | GitHub: create an issue; returns number and url. |
| `github_update_issue` | owner*:string, repo*:string, number*:integer, state:string, title:string, body:string | GitHub: update an issue (state=open|closed, optional title/body). |
| `github_comment_issue` | owner*:string, repo*:string, number*:integer, body*:string | GitHub: comment on an issue or pull request. |
| `github_list_prs` | owner*:string, repo*:string, state:string, limit:integer | GitHub: list pull requests (number, title, head, base). |
| `github_create_pr` | owner*:string, repo*:string, title*:string, head*:string, base*:string, body:string | GitHub: open a pull request from head into base. |
| `github_search_repos` | query*:string, limit:integer | GitHub: search repositories by keyword. |
| `notion_search` | query:string, page_size:integer | Notion: search pages/databases by title. |
| `notion_get_page` | page_id*:string | Notion: page metadata (id, title, url). |
| `notion_get_page_markdown` | page_id*:string | Notion: page content as markdown. |
| `notion_get_blocks` | block_id*:string, page_size:integer | Notion: child blocks of a page/block. |
| `notion_append_blocks` | block_id*:string, text:string, children:array | Notion: append a paragraph (text) or raw children blocks. |
| `notion_query_database` | database_id*:string, filter:object | Notion: query a database (optional filter). |
| `telegram_get_me` |  | Telegram: bot identity (username, id, can_join_groups). |
| `telegram_get_updates` | offset:integer, limit:integer | Telegram: recent updates (messages). Use to discover a chat_id. |
| `telegram_get_chat` | chat_id*:string | Telegram: chat metadata (title, type). |
| `telegram_send_message` | chat_id*:string, text*:string | Telegram: send a text message to a chat. |
| `telegram_edit_message` | chat_id*:string, message_id*:integer, text*:string | Telegram: edit a message the bot sent. |
| `telegram_delete_message` | chat_id*:string, message_id*:integer | Telegram: delete a message the bot sent. |
| `discord_get_me` |  | Discord: the bot's own user (id, username). |
| `discord_list_guilds` |  | Discord: guilds the bot is in. Empty until the bot is invited (see discord_invite_url). |
| `discord_list_channels` | guild_id*:string | Discord: channels in a guild (bot must be a member). |
| `discord_invite_url` | permissions:string | Discord: OAuth2 URL to invite the bot to a server. permissions is a bitfield string ('8' = Administrator). |

## author

- **Prompt:** `prompts/author.md`
- **Description:** Writes a document (PDF, Word, or Excel) from a request and renders it as a
real file: reports, briefs, summaries, comparisons, spreadsheets. Use
whenever the user wants an artifact they can open, print or edit — not
for a question that a chat answer satisfies.

- **Temperature:** 0.35 · **Max tokens:** 65536
- **Tools (5):**

| Tool | Parameters (* = required) | What it does |
|---|---|---|
| `render_document` | format*:string, typeset:string, title*:string, subtitle:string, author_name:string, toc:boolean, running_header:string, page_size:string, orientation:string, margins:string, columns:integer, style:string, citation_style:string, references:array, slide_size:string, blocks:array, sheets:array | Render a PDF, PowerPoint, Word or Excel file and get a downloadable artifact back. Write the content as blocks, not as a blob of text: the layout follows the block structure. Block types: heading, paragraph, bullets, num |
| `read_artifact` | artifact_id*:string, offset:integer, limit:integer | Read the full text of an upstream result that was too large to inline. INPUTS shows large results as an `artifact` handle with a short preview; call this with that handle to get the whole thing when you need the detail.  |
| `web_search` | query*:string, max_results:integer | Search the web (gateway chain: Tavily, optional Brave, DuckDuckGo, Marginalia). Hard-capped at 5 results. |
| `search_images` | query*:string, max_results:integer, commercial_only:boolean | Find CC-licensed pictures for a document, with the licence and creator attached. Returns candidates only — nothing is stored until `fetch_image`. Use it when a figure would carry real information a paragraph cannot: a pl |
| `fetch_image` | url*:string, credit:string, filename:string | Download one licensed image and file it into Documents so a document can embed it. This is what makes `render_document`'s `image` block usable for anything the user did not upload themselves: it returns the exact block t |

## browser

- **Prompt:** `prompts/browser.md`
- **Description:** Fetches and interacts with web pages through a four-layer cascade
(extract, deterministic, a11y, vision). Inputs in metadata: url
(required) and goal (required). Returns BrowserOutput with the
chosen layer surfaced as output.path. Use when Researcher's
fetch_url is insufficient: JavaScript-rendered content, interactive
widgets, multi-page workflows.

- **Temperature:** 0.0 · **Max tokens:** 1024
- **Tools (0):**

  _None — text-only node (never calls tools through the gateway channel)._

## coder

- **Prompt:** `prompts/coder.md`
- **Description:** Implements changes against the real project - reads it first, edits it, then runs the project's own checks and fixes what fails.
- **Temperature:** 0.2 · **Max tokens:** 65536
- **Graph:** internal successors: ['sandbox_executor']
- **Tools (18):**

| Tool | Parameters (* = required) | What it does |
|---|---|---|
| `read_file` | path*:string, start_line:integer, end_line:integer, offset:integer, limit:integer | Read a UTF-8 text file, optionally a 1-based inclusive line range via start_line/end_line (e.g. read_file("t.py", start_line=30, end_line=40)). Returns raw `content` plus `numbered` (lines prefixed "N: ") so you can cite |
| `list_dir` | path:string | List a directory inside the sandbox. |
| `search_files` | pattern*:string, path:string, max_hits:integer, include:string, ignore_case:boolean, context:integer | Regex-search file contents inside the sandbox (this is the grep). Skips binaries, caps hits. Use `include` to scope to a file glob (e.g. "*.py") and `ignore_case` for a case-insensitive match. |
| `find_symbol` | name*:string, path:string, max_hits:integer | Find where a function/class is DEFINED and every place it is USED, with line numbers and definitions reported separately from call sites. Better than regex search, which cannot tell a definition from a use. |
| `document_symbols` | path*:string | The file's outline: classes, functions, methods, constants. Read this before editing so you know what exists. Exact for Python (ast), conservative elsewhere. |
| `find_references` | name*:string, path:string, max_hits:integer | Every USE of a symbol, EXCLUDING docstrings, comments and string literals, with the declaration reported separately. Use this instead of find_symbol when you need to know what a change would touch. |
| `blast_radius` | name*:string, path:string, max_files:integer | What a change to this symbol would touch: files ranked by reference count, plus a low/medium/high risk. Ask this BEFORE editing anything shared. |
| `preview_edit` | path*:string, name*:string, code*:string, mode:string | Render a symbol edit as a unified diff. WRITES NOTHING. Target the symbol BY NAME so you never compute line:column and cannot edit the wrong function. |
| `apply_symbol_edit` | path*:string, name*:string, code*:string, mode:string | Apply a symbol edit that preview_edit showed you. WRITES TO DISK. Always preview first - the diff is the only way to confirm you changed the intended symbol. |
| `create_file` | path*:string, content*:string | Create a new file in the sandbox; errors if it exists. Missing parent folders are created automatically. |
| `update_file` | path*:string, content*:string | Overwrite an existing sandbox file. |
| `edit_file` | path*:string, find*:string, replace*:string, replace_all:boolean, start_line:integer, end_line:integer | The single verified edit tool: replace/insert/delete code. Give start_line/end_line (from read_file numbered output) + find = the EXACT current code in that range; the harness double-checks it matches before writing and  |
| `delete_file` | path*:string | Delete a sandbox file or empty directory (refuses non-empty dirs). |
| `run_checks` | path:string, timeout:integer | Run this project's own lint/typecheck/test suite and report the real exit code and output. Detect the checker from what the project contains (pyproject/pytest.ini -> pytest, tsconfig.json -> tsc, package.json -> npm test |
| `git_inspect` | path:string, target:string, max_chars:integer | See what changed: target='status' for changed files, 'diff' for the patch, 'log' for recent commits. Use 'diff' to review your own edits before declaring the work done. |
| `index_document` | path*:string, chunk_size:integer, overlap:integer | Chunk a sandbox file into Memory as searchable facts for later vector queries. |
| `read_artifact` | artifact_id*:string, offset:integer, limit:integer | Read the full text of an upstream result that was too large to inline. INPUTS shows large results as an `artifact` handle with a short preview; call this with that handle to get the whole thing when you need the detail.  |
| `submit_code` | code*:string, why:string, read:array | Deliver the finished program for the sandbox handoff, exactly as written. The orchestrator captures `code` verbatim from this call and the sandbox_executor node runs it — structured delivery, no text parsing. Include `wh |

## computer

- **Prompt:** `prompts/computer.md`
- **Description:** Requests a gated action on the user's local machine via the
computer_action tool (run_command / read_file / write_file /
open_app). Computer-use is OFF unless the host set
COMPUTER_USE_ENABLED=true; in dry-run mode it only describes what it
would do. Sensitive commands return status 'pending' and wait for the
user to approve in the UI. Use only when the user explicitly asks the
agent to operate their computer.

- **Temperature:** 0.1 · **Max tokens:** 1200
- **Tools (1):**

| Tool | Parameters (* = required) | What it does |
|---|---|---|
| `computer_action` | action*:string, params*:object | Gated computer-use on the user's machine. High-level: drive_app (natural-language goal against a NAMED desktop app: params.app + params.goal), run_command, read_file, write_file, open_app. Low-level daemon primitives: la |

## critic

- **Prompt:** `prompts/critic.md`
- **Description:** Evaluates an upstream node's output; emits pass or fail with rationale.
- **Temperature:** 0.0 · **Max tokens:** 1500
- **Tools (1):**

| Tool | Parameters (* = required) | What it does |
|---|---|---|
| `read_artifact` | artifact_id*:string, offset:integer, limit:integer | Read the full text of an upstream result that was too large to inline. INPUTS shows large results as an `artifact` handle with a short preview; call this with that handle to get the whole thing when you need the detail.  |

## distiller

- **Prompt:** `prompts/distiller.md`
- **Description:** Extracts structured fields from raw text or page content.
- **Temperature:** 0.1 · **Max tokens:** 65536
- **Graph:** critic: inserted on every outgoing edge
- **Tools (1):**

| Tool | Parameters (* = required) | What it does |
|---|---|---|
| `read_artifact` | artifact_id*:string, offset:integer, limit:integer | Read the full text of an upstream result that was too large to inline. INPUTS shows large results as an `artifact` handle with a short preview; call this with that handle to get the whole thing when you need the detail.  |

## formatter

- **Prompt:** `prompts/formatter.md`
- **Description:** Renders the final answer for the user. Conventional terminal node — its output.final_answer is what the executor returns.
- **Temperature:** None · **Max tokens:** 65536
- **Tools (4):**

| Tool | Parameters (* = required) | What it does |
|---|---|---|
| `web_search` | query*:string, max_results:integer | Search the web (gateway chain: Tavily, optional Brave, DuckDuckGo, Marginalia). Hard-capped at 5 results. |
| `fetch_url` | url*:string, timeout:integer, refresh:boolean | Fetch clean markdown from a URL (trafilatura extraction). 7-day cache; pass refresh=true to bypass. |
| `search_knowledge` | query*:string, k:integer | Vector search over the agent's indexed knowledge base. |
| `read_document` | doc_id*:string, start_chunk:integer, count:integer | Read an indexed document in document order, chunk by chunk, with the full text of each chunk. Use it when the document itself is the subject - summarising it, walking its sections, checking an early claim against the end |

## planner

- **Prompt:** `prompts/planner.md`
- **Description:** Decomposes user queries into the initial DAG and synthesises recovery subgraphs on node failure.
- **Temperature:** 0.4 · **Max tokens:** 65536
- **Tools (0):**

  _None — text-only node (never calls tools through the gateway channel)._

## researcher

- **Prompt:** `prompts/researcher.md`
- **Description:** Performs multi-step web research and produces normalised text outputs.
- **Temperature:** 0.7 · **Max tokens:** 65536
- **Tools (15):**

| Tool | Parameters (* = required) | What it does |
|---|---|---|
| `web_search` | query*:string, max_results:integer | Search the web (gateway chain: Tavily, optional Brave, DuckDuckGo, Marginalia). Hard-capped at 5 results. |
| `fetch_url` | url*:string, timeout:integer, refresh:boolean | Fetch clean markdown from a URL (trafilatura extraction). 7-day cache; pass refresh=true to bypass. |
| `arxiv_search` | query*:string, max_results:integer | Search arXiv papers (free, no key): title, authors, date, summary, PDF URL. |
| `wikipedia_search` | query*:string | Search Wikipedia + top-hit intro summary (free, no key). |
| `openalex_search` | query*:string, max_results:integer | Search peer-reviewed literature via OpenAlex (free, no key): title, authors, year, citations, DOI, open-access URL. |
| `news_search` | query*:string, days_back:integer, max_results:integer | Time-filtered news search via GDELT (free, no key). |
| `fetch_pdf` | url*:string, timeout:integer | Fetch a PDF (paper, report, spec) as markdown text, capped at ~30k chars. |
| `extract_tables` | url*:string, max_tables:integer, max_rows:integer | Pull HTML tables from a URL as structured rows (no browser, fast). |
| `wayback_fetch` | url*:string, timestamp:string | Fetch the Wayback Machine's archived copy of a URL (free, no key); optional YYYYMMDDhhmmss timestamp. |
| `remember_preference` | preference*:string, keywords:array, supersedes:string | Record a standing user preference (units, tone, length, formatting, defaults). Recalled on later unrelated tasks. |
| `recall_preferences` | k:integer | List every standing user preference on record, newest first. |
| `read_artifact` | artifact_id*:string, offset:integer, limit:integer | Read the full text of an upstream result that was too large to inline. INPUTS shows large results as an `artifact` handle with a short preview; call this with that handle to get the whole thing when you need the detail.  |
| `computer_action` | action*:string, params*:object | Gated computer-use on the user's machine. High-level: drive_app (natural-language goal against a NAMED desktop app: params.app + params.goal), run_command, read_file, write_file, open_app. Low-level daemon primitives: la |
| `search_images` | query*:string, max_results:integer, commercial_only:boolean | Find CC-licensed pictures for a document, with the licence and creator attached. Returns candidates only — nothing is stored until `fetch_image`. Use it when a figure would carry real information a paragraph cannot: a pl |
| `fetch_image` | url*:string, credit:string, filename:string | Download one licensed image and file it into Documents so a document can embed it. This is what makes `render_document`'s `image` block usable for anything the user did not upload themselves: it returns the exact block t |

## retriever

- **Prompt:** `prompts/retriever.md`
- **Description:** Searches Memory and the FAISS index for material relevant to a query.
- **Temperature:** 0.2 · **Max tokens:** 65536
- **Tools (4):**

| Tool | Parameters (* = required) | What it does |
|---|---|---|
| `search_knowledge` | query*:string, k:integer | Vector search over the agent's indexed knowledge base. |
| `read_document` | doc_id*:string, start_chunk:integer, count:integer | Read an indexed document in document order, chunk by chunk, with the full text of each chunk. Use it when the document itself is the subject - summarising it, walking its sections, checking an early claim against the end |
| `recall_preferences` | k:integer | List every standing user preference on record, newest first. |
| `remember_preference` | preference*:string, keywords:array, supersedes:string | Record a standing user preference (units, tone, length, formatting, defaults). Recalled on later unrelated tasks. |

## sandbox_executor

- **Prompt:** `prompts/sandbox_executor.md`
- **Description:** Runs code from a Coder node in the sandbox and returns stdout, stderr, exit code, and any generated files.
- **Temperature:** 0.0 · **Max tokens:** 4000
- **Tools (0):**

  _None — text-only node (never calls tools through the gateway channel)._

## studio_coder

- **Prompt:** `prompts/studio_coder_delegate.md`
- **Description:** Delegates a coding task to the Studio coding agent, which edits the session's real project (reads, writes, runs the project's checks) and reports what changed. Use for changes to the actual codebase, not the throwaway sandbox.
- **Temperature:** 0.2 · **Max tokens:** 8192
- **Tools (1):**

| Tool | Parameters (* = required) | What it does |
|---|---|---|
| `studio_coder` | task*:string, paths:array, session:string, read_only:boolean | Delegate a whole coding task to the Studio coding agent — the full code agent that reads, edits and runs the project's OWN checks on the session's REAL project roots (NOT the throwaway sandbox). Use when the goal is to c |

## summariser

- **Prompt:** `prompts/summariser.md`
- **Description:** Condenses long content into a short form.
- **Temperature:** 0.3 · **Max tokens:** 65536
- **Tools (1):**

| Tool | Parameters (* = required) | What it does |
|---|---|---|
| `read_artifact` | artifact_id*:string, offset:integer, limit:integer | Read the full text of an upstream result that was too large to inline. INPUTS shows large results as an `artifact` handle with a short preview; call this with that handle to get the whole thing when you need the detail.  |

## vision_file

- **Prompt:** `prompts/vision_file.md`
- **Description:** Describes or answers questions about a LOCAL image file via the V9
vision model. Inputs in metadata: path (required local image path)
and goal (optional question). Use for "what's in this screenshot?",
"read the text in this image", "describe my photo".

- **Temperature:** 0.2 · **Max tokens:** 1200
- **Tools (0):**

  _None — text-only node (never calls tools through the gateway channel)._

