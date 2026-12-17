# Aria — Architecture & Product Reference

> Companion to the research report (`Aria-Architecture-Paper.pdf`). This file
> holds the product-manual material (console surfaces, per-skill tool grants,
> subsystem notes) that is intentionally kept out of the paper.

## Console surfaces

- **Mission** — landing/orientation; reads agent + gateway health.
- **Chat** — fast single-call answers with memory + document grounding; no DAG.
- **Research** — submit a brief, watch the DAG run live (graph, inspector, timeline, report).
- **Runs** — registry of stored runs (status, node counts, cost, age) + replay.
- **Memory** — browse/search/write memory (facts, prefs, notes, drawers).
- **Documents** — upload, enable/disable, reindex, preview, search; the grounding corpus.
- **Authoring** — prose request → rendered file; focus mode.
- **Code** — read-only workspace browser.
- **Studio** — coding workspace: explorer, editor, diff (Keep/Revert), terminal, checkpoints, agent.
- **Model Lab** — small-model showcase + playground.
- **Scheduler** — scheduled tasks and self-wakes.
- **Skills** — capability packs + per-tool enable/disable.
- **Apps** — generated app surfaces + prefabs.
- **Ledger** — spend by skill, turn history, reliability.
- **Architecture** — the system's own structure.
- **Parts** — 3D mesh analysis + repair.
- **Computer** — desktop-control actions + approval queue (`?cu=1`).
- **Settings** — env + read-only config status.
- **DocSetup** — authoring format/engine/layout setup.

## Skills and their tool types

Tool types: web, knowledge, files, code-exec, render, channel, schedule, computer/browser, parts/apps, none.

| Skill | Tool types | Tools |
|---|---|---|
| planner | none | — (text-only) |
| critic | knowledge | read_artifact |
| distiller | knowledge | read_artifact |
| summariser | knowledge | read_artifact |
| formatter | web, knowledge | web_search, fetch_url, search_knowledge, read_document |
| retriever | knowledge | search_knowledge, read_document, recall_preferences, remember_preference |
| researcher | web, knowledge | web_search, fetch_url, arxiv_search, wikipedia_search, openalex_search, news_search, fetch_pdf, extract_tables, wayback_fetch, remember_preference, recall_preferences, read_artifact, computer_action, search_images, fetch_image |
| author | render, knowledge, web | render_document, read_artifact, web_search, search_images, fetch_image |
| deck | render, knowledge, web | render_document, read_artifact, web_search, search_images, fetch_image |
| coder | files, code-exec | read_file, list_dir, search_files, find_symbol, document_symbols, find_references, blast_radius, preview_edit, apply_symbol_edit, create_file, update_file, edit_file, delete_file, run_checks, git_inspect, index_document |
| studio_coder | code-exec | studio_coder |
| sandbox_executor | none | — (runs the coder's code) |
| browser | computer/browser | — (self-contained cascade) |
| computer | computer | computer_action |
| vision_file | none | — (one vision call) |
| action | channel, schedule, knowledge, web | send_telegram, send_email, create_calendar_event, calendar_query, gmail_*, zoho_mail_*, zoho_calendar_*, github_*, notion_*, slack_*, discord_*, telegram_*, ntfy_*, zoho_cliq_message, bluesky_post, mastodon_post, google_chat_message, web_search, fetch_url, search_knowledge, read_document, read_artifact, schedule_task, schedule_self, list/cancel/enable_scheduled, list_channels, check_channel, load_tool_bundle |
| part_analyst | parts | parts_list, part_get, part_analyse, part_set_view |
| part_engineer | parts | parts_list, part_get, part_analyse, part_repair, part_optimise, part_start_loop, part_job_status, part_cancel_job, part_export, part_set_view |
| part_blender | parts | blender_status, blender_catalog, blender_part_op, blender_part_render, blender_rna_get, blender_rna_set, blender_python |
| app_worker | apps | app_list, app_get, app_build, app_action |
| app_builder | none | — (invokes the builder directly) |

## Subsystem notes

- **AG-UI protocol** — additive endpoint streaming chat turns in a standards event vocabulary.
- **Voice** — TTS returns a WAV from a local model; STT accepts transcription; long text is chunked.
- **Persona & feedback** — an evolving model-written impression; per-node feedback becomes durable memory when it generalises.
- **Templates** — saved query templates, listable and runnable.
- **Code intelligence** — symbol/reference indexing and a project map; terminal and git panels operate on the session roots.
- **Studio browser** — a persistent Chromium session backs the studio browser pane.
- **Flags** — runtime kill-switches (code workspace, browser tools, headed mode) live outside config so the operator can disable a surface even when config is unreachable.