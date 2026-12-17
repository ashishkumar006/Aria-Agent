"""Pydantic output models for MCP tools.

Every tool annotates its return with one of these models, so the
advertised outputSchema is compact and organised for the model
(field names + types) instead of an untyped dict. Functions still
return plain dicts — FastMCP validates/serialises against the model
on the wire, and direct Python callers (tests, skills) keep getting
dicts. All fields are optional and extra keys pass through: tools
return error branches ({"ok": False, "error": ...}) alongside
success shapes, and a strict model would reject its own errors.
"""

from typing import Any

from pydantic import BaseModel, ConfigDict


class ToolOut(BaseModel):
    """Shared shape of passthrough/gateway tools: ok/error plus
    whatever the downstream returned (extra keys pass through)."""

    model_config = ConfigDict(extra="allow")

    ok: bool | None = None
    error: str | None = None
    result: Any | None = None

class ApplySymbolEditOut(ToolOut):
    applied: Any | None = None

class BlastRadiusOut(ToolOut):
    symbol: Any | None = None
    blast: Any | None = None

class BlenderPartOpOut(ToolOut):
    part_id: Any | None = None
    version: Any | None = None
    faces: Any | None = None
    operator: Any | None = None
    versions: Any | None = None
    note: Any | None = None

class BrowserStatusOut(ToolOut):
    session: str | None = None

class BrowserVerifyOut(ToolOut):
    passed: Any | None = None
    reason: str | None = None
    url: str | None = None
    assertions: Any | None = None

class CancelScheduledOut(ToolOut):
    cancelled: Any | None = None
    schedule_id: Any | None = None

class CreateFileOut(ToolOut):
    path: str | None = None
    size_bytes: int | None = None

class DeleteFileOut(ToolOut):
    path: str | None = None
    deleted: Any | None = None

class DiscordMessageOut(ToolOut):
    ts: Any | None = None
    channel: str | None = None

class DocumentSymbolsOut(ToolOut):
    file: Any | None = None
    symbols: Any | None = None

class EditFileOut(ToolOut):
    path: str | None = None
    replacements: Any | None = None
    size_bytes: int | None = None
    start_line: Any | None = None
    end_line: Any | None = None
    new_line_count: Any | None = None

class ExtractTablesOut(ToolOut):
    url: str | None = None
    n_tables: Any | None = None
    tables: Any | None = None

class FetchPdfOut(ToolOut):
    status: str | None = None
    content_type: Any | None = None
    pages: Any | None = None
    pages_read: Any | None = None
    title: str | None = None
    length_bytes: int | None = None
    truncated: bool | None = None
    text: str | None = None
    untrusted: Any | None = None
    injection_flags: Any | None = None

class FindReferencesOut(ToolOut):
    symbol: Any | None = None
    references: Any | None = None
    definitions: Any | None = None

class FindSymbolOut(ToolOut):
    symbol: Any | None = None
    definitions: Any | None = None
    usages: Any | None = None
    definition_count: Any | None = None
    usage_count: Any | None = None

class GitActionOut(ToolOut):
    action: Any | None = None
    summary: Any | None = None
    moves_head: Any | None = None
    exit_code: int | None = None
    output: str | None = None
    stderr: str | None = None
    refused: Any | None = None

class GitInspectOut(ToolOut):
    target: Any | None = None
    exit_code: int | None = None
    output: str | None = None
    truncated: bool | None = None
    stderr: str | None = None

class IndexDocumentOut(ToolOut):
    path: str | None = None
    source: str | None = None
    doc_id: Any | None = None
    doc_version: Any | None = None
    chunks_indexed: Any | None = None
    chunk_size: Any | None = None
    overlap: Any | None = None
    warning: Any | None = None

class ListDirOut(ToolOut):
    path: str | None = None
    count: int | None = None
    names: list[Any] | None = None
    entries: list[Any] | None = None

class ListScheduledOut(ToolOut):
    schedules: Any | None = None

class MakeDirOut(ToolOut):
    path: str | None = None
    created: Any | None = None

class PreviewEditOut(ToolOut):
    path: str | None = None
    mode: Any | None = None
    detail: Any | None = None
    notes: Any | None = None
    diff: Any | None = None
    applied: Any | None = None

class ProjectMapOut(ToolOut):
    indexed: Any | None = None
    tree: Any | None = None
    entry_points: Any | None = None
    note: Any | None = None
    path: str | None = None
    symbols: Any | None = None

class ReadArtifactOut(ToolOut):
    artifact_id: Any | None = None
    title: str | None = None
    size_bytes: int | None = None
    content_type: Any | None = None
    total_chars: Any | None = None
    offset: Any | None = None
    returned_chars: Any | None = None
    truncated: bool | None = None
    next_offset: int | None = None
    content: str | None = None

class ReadDocumentOut(ToolOut):
    doc_id: Any | None = None
    filename: Any | None = None
    status: str | None = None
    total_chunks: Any | None = None
    start: Any | None = None
    returned_chunks: Any | None = None
    next_start: Any | None = None
    text: str | None = None

class ReadFileOut(ToolOut):
    path: str | None = None
    size_bytes: int | None = None
    line_count: int | None = None
    start_line: Any | None = None
    end_line: Any | None = None
    returned_lines: int | None = None
    truncated: bool | None = None
    next_offset: int | None = None
    content: str | None = None
    numbered: Any | None = None
    encoding: str | None = None

class RecordObservationOut(ToolOut):
    status: str | None = None
    id: str | int | None = None
    observation: Any | None = None
    note: Any | None = None

class RememberPreferenceOut(ToolOut):
    id: str | int | None = None
    kind: str | None = None
    drawer: str | None = None
    descriptor: str | None = None

class RenderDocumentOut(ToolOut):
    artifact: Any | None = None
    filename: Any | None = None
    format: str | None = None
    bytes: Any | None = None
    blocks: Any | None = None
    stats: Any | None = None
    note: Any | None = None

class RunChecksOut(ToolOut):
    path: str | None = None
    checks_run: Any | None = None
    results: list[Any] | None = None
    note: Any | None = None

class RunCommandOut(ToolOut):
    exit_code: int | None = None
    stdout: str | None = None
    stderr: str | None = None
    duration_ms: int | None = None
    timed_out: Any | None = None
    truncated: bool | None = None
    sandbox: Any | None = None
    shell: Any | None = None
    cwd: str | None = None
    command: str | None = None
    refused: Any | None = None

class SaveAsDocumentOut(ToolOut):
    document_id: Any | None = None
    filename: Any | None = None
    bytes: Any | None = None
    note: Any | None = None
    status: str | None = None
    already_indexed: Any | None = None

class ScheduleTaskOut(ToolOut):
    accepted_when: Any | None = None

class ScheduleWakeOut(ToolOut):
    status: str | None = None
    schedule_id: Any | None = None
    wakes_left: Any | None = None
    parent: Any | None = None
    message: str | None = None

class SearchFilesOut(ToolOut):
    pattern: str | None = None
    hits: list[Any] | None = None
    n_hits: Any | None = None
    files_scanned: Any | None = None
    truncated: bool | None = None

class SearchImagesOut(ToolOut):
    results: list[Any] | None = None
    count: int | None = None
    note: Any | None = None
    status: str | None = None
    message: str | None = None

class SendTelegramOut(ToolOut):
    sent_file: Any | None = None

class SlackMessageOut(ToolOut):
    ts: Any | None = None
    channel: str | None = None

class StudioCoderOut(ToolOut):
    session: str | None = None
    read_only: Any | None = None
    files_changed: Any | None = None
    file_count: Any | None = None
    tool_calls: Any | None = None
    summary: Any | None = None
    errors: list[Any] | None = None

class SubmitCodeOut(ToolOut):
    received_chars: Any | None = None
    note: Any | None = None

class UpdateFileOut(ToolOut):
    path: str | None = None
    size_bytes: int | None = None

class VerifyCitationsOut(ToolOut):
    checked: Any | None = None
    reachable: Any | None = None
    quotes_verified: Any | None = None
    unreachable: Any | None = None
    quote_mismatches: Any | None = None
    verdict: Any | None = None
    rows: Any | None = None

class WaybackFetchOut(ToolOut):
    snapshot_url: Any | None = None

class WikipediaSearchOut(ToolOut):
    results: list[Any] | None = None
    top_summary: Any | None = None
