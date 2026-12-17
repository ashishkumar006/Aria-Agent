# Aria — API Reference (prose)

> Companion to the research report. Endpoint reference in prose (no code).

## Console & static
The console is served at the root, with one route per section and static bundles for scripts and styles.

## Chat & runs
A chat request is submitted to a single endpoint that streams progress; threads and their preferences are listed and updated; a summary endpoint lists stored runs with status, node counts, cost, and age; and session, graph, and node endpoints expose the persisted run for inspection and replay.

## Documents & artefacts
A document can be listed, uploaded, enabled or disabled, reindexed, deleted, and previewed; a search endpoint returns ranked chunks; and artefact endpoints serve rendered files, previews, and slide images.

## Memory & profile
Memory can be listed, searched, written, and deleted, with a policy drawer and a profile and persona surface.

## Apps & A2UI
Apps can be listed, created, built, actioned, refreshed, and deleted; a catalogue and validation endpoint support generated surfaces; and prefab endpoints serve reusable templates.

## Code & Studio
The code surface lists roots, workspaces, trees, and files, runs checks, and manages edits, hunks, and checkpoints; the studio surface adds sessions, runs, a live view, mentions, commands, commit messages, search and replace, a journal, git, and a browser pane.

## Scheduler & notifications
Scheduled tasks can be listed, created, enabled, disabled, and purged; notifications and acknowledgement threads are listed and written; and channel inbound, threads, and notify targets are exposed.

## Parts, voice & configuration
Parts can be listed, created, analysed, optimised, and exported, with jobs and capabilities; voice endpoints return speech and accept transcription; and configuration, capabilities, cost, audit, tools, and health endpoints round out the surface.