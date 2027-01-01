#!/usr/bin/env python3
"""
herdr_loop.py (v4): an automated research loop on Herdr.

This script is the CLI entrypoint and public compatibility facade over the `sloop/` package.
Run `python3 herdr_loop.py --help` for usage, or `python3 herdr_loop.py app` to open Sloop.
"""
from __future__ import annotations

import sys
from pathlib import Path

_HERE = str(Path(__file__).resolve().parent)
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

from sloop import config as _config  # noqa: E402
from sloop.config import (  # noqa: E402, F401
    available_chat_models,
    installed_clis,
    preflight_roles,
    resolve_model_setting,
    resolve_role_spec,
    resolve_swarm_explorer_specs,
)
from sloop.heavy_lock import (  # noqa: E402, F401
    acquire_heavy_slot,
    heavy_lock_command,
    machine_specs_summary,
    read_heavy_lock_state,
)
from sloop.swarm import (  # noqa: E402, F401
    SwarmMixin,
    diff_summary,
    parse_candidate_packet,
    parse_comparative_notes,
    parse_max_local_heavy,
    parse_max_local_heavy_line,
    parse_swarm_approaches,
    parse_swarm_contract,
    parse_swarm_decision,
    parse_swarm_spec,
    remove_swarm_worktree,
    render_swarm_contract,
)
from sloop.briefing import (  # noqa: E402, F401
    briefing_busy_file,
    briefing_file,
    briefing_view,
    generate_briefing,
    generate_status,
    status_busy,
    is_briefing_busy,
    read_live_briefing_settings,
    resolve_briefing_model,
)
from sloop.cli import (  # noqa: E402, F401
    CLI_DOC,
    HELP_TEXT,
    archive_previous,
    ask_yes,
    base_state,
    cmd_client,
    cmd_panel,
    cmd_run,
    format_response,
    format_status,
    live_loops,
    locate,
    main,
    migrate_files_v2,
    migrate_v2,
    parse_input,
    request,
    setup_logging,
    wizard,
)
from sloop.gitops import (  # noqa: E402, F401
    add_git_exclude,
    batch_commit_subjects,
    commit_diff,
    commit_paths,
    commit_summaries,
    dirty,
    discover_goal_files,
    find_repo,
    git,
    git_head,
    git_ok,
    is_git,
    is_worktree,
    shared_entries,
)
from sloop.herdr import (  # noqa: E402, F401
    AgentGone,
    HerdrError,
    StopLoop,
    _find,
    agent_read_tail,
    agent_status,
    herdr,
    herdr_attach_argv,
    herdr_check,
    herdr_server_argv,
    herdr_server_up,
    herdr_sockets,
    herdr_status,
    herdr_tested,
    run_headless_turn,
    sock_alive,
)
from sloop.loop import Loop  # noqa: E402, F401
from sloop.prompts import (  # noqa: E402, F401
    load_rules,
    marker_lines,
    marker_options,
    protocol_text,
    rules_dir,
    rules_signature,
)
from sloop.record import (  # noqa: E402, F401
    CAP_HEAD,
    MS_HEAD,
    has_record_files,
    has_record,
    reserved_milestones,
    capabilities_diff,
    capabilities_parts,
    capabilities_problem,
    claim_badges,
    draft_objective_amendment,
    experiments_view,
    hypotheses_view,
    finding_status,
    is_operational_experiment,
    milestones_diff,
    milestones_parts,
    milestones_problem,
    objective_drift,
    parse_capabilities,
    parse_milestones,
    parse_record_lines,
    parse_terms,
    placed_claims,
    plan_milestone,
    plan_mode,
    record_summary_view,
    record_view,
    rename_objective,
    render_claims_md,
    search_project,
    set_capability_field,
    set_capability_status,
    set_milestone_field,
    slice_experiment_detail,
    slice_experiments,
    slice_records,
    slice_story,
    set_milestone_status,
    write_record,
)
from sloop.feed import (  # noqa: E402, F401
    briefing_since,
    checkpoint_list_view,
    feed_view,
    parse_question_options,
)
from sloop.slides import (  # noqa: E402, F401
    SLIDES_REWRITES,
    clear_slides_job,
    cold_read_slides_deck,
    export_slides_html,
    extract_slides_html,
    format_slides_review_feedback,
    generate_outline,
    generate_slides,
    is_html_deck,
    is_slides_busy,
    outline_needs_refresh,
    resolve_reporter_model,
    resumable_slides_job,
    review_slides_deck,
    run_slides_pipeline,
    slide_entries,
    slides_busy_file,
    slides_diff,
    slides_diff_detail,
    slides_job_file,
    slides_models,
    slides_progress,
    slides_reviewer_model,
    slides_view,
    split_slides,
    storyline_eras,
)
from sloop.slides_lint import (  # noqa: E402, F401
    compact_lint,
    deck_headlines,
    deck_text,
    format_lint_feedback,
    lint_deck,
    lint_repo_deck,
    lint_summary,
    load_lint_rules,
    parse_slides,
)
from sloop.slides_story import (  # noqa: E402, F401
    STORY_HEADINGS,
    build_inputs,
    canonical_capabilities_problems,
    capability_title_problems,
    check_storyline,
    concept_order_problems,
    critique_storyline,
    fit_file,
    format_critic_feedback,
    format_fit_feedback,
    inputs_file,
    load_fit_report,
    load_storyline,
    objective_opening_problems,
    parse_story,
    piece_slides_problems,
    read_story,
    record_story_file,
    save_fit_report,
    save_storyline,
    story_file,
    story_needs_revision,
    story_problems,
    story_template,
    storyline_file,
    storyline_structure_changed,
    storyline_summary_text,
    trace_numbers,
    write_story,
)
from sloop.util import (  # noqa: E402, F401
    Agent,
    Paths,
    clip_words,
    directive_plain,
    first_line_of,
    format_note_block,
    heading_body,
    jsonl_dicts,
    load_json,
    loop_key,
    mtime,
    new_health,
    newest,
    notify_os,
    objective_file,
    parse_notes_blocks,
    parse_notes_items,
    parse_plan,
    parse_wait_for,
    parse_wait_log,
    read_marker,
    read_text,
    rel,
    save_json,
    section,
    slugify,
    sock_path,
    split_note_input,
    state_dir,
    step_gist,
    strip_ansi,
    strip_markers,
    tail_file,
    team_of,
)
from sloop.cleanup import code_size  # noqa: E402, F401
from sloop.codeview import (  # noqa: E402, F401
    code_commit,
    code_context,
    code_file,
    code_tree,
)
from sloop.plain import (  # noqa: E402, F401
    clear_plain_job,
    generate_plain,
    is_plain_busy,
    lint_plain_piece,
    lint_plain_text,
    lint_request_text,
    plain_busy_file,
    plain_job_file,
    plain_models,
    plain_progress_pct,
    plain_view,
    read_live_plain_settings,
    resumable_plain_job,
    rewrite_request_plain,
    strip_status_prefix,
)
from sloop.glossary import (  # noqa: E402, F401
    CORE_GLOSSARY,
    explain_term,
    extract_briefing_terms,
    glossary_file,
    glossary_view,
    merge_glossary_terms,
)
from sloop.viz import (  # noqa: E402, F401
    audit_viz_provenance,
    create_viz_job,
    delete_viz,
    format_viz_review_feedback,
    inspect_reference,
    lint_viz_text,
    normalize_viz_scope,
    parse_viz_response,
    peek_file_schema,
    render_viz_frame_html,
    rerun_viz_data,
    resolve_allowed_files,
    review_viz,
    run_extract_script,
    run_extract_script_audited,
    run_viz_job,
    sources_stale,
    starter_suggestions,
    viz_data_catalog,
    viz_dir,
    viz_index_file,
    viz_item_view,
    viz_list_view,
    viz_models,
    viz_progress,
    viz_reviewer_model,
)
from sloop.storage import (  # noqa: E402, F401
    check_volume_free,
    cleanup_retired_teams,
    compress_uncompressed_runs,
    disk_notice_for_agent,
    find_large_tracked_files,
    fmt_bytes,
    inspect_retired_teams,
    large_commit_files,
    load_storage_config,
    prune_old_slide_versions,
    repo_prior_work,
    rotate_file_if_large,
    set_project_budget,
    storage_alerts_fast,
    storage_cache_file,
    storage_clean,
    storage_clean_many,
    storage_config_file,
    storage_scan,
)

__doc__ = CLI_DOC

__all__ = [
    "Agent", "AgentGone", "CLI_DOC", "HELP_TEXT", "HerdrError", "Loop", "MS_HEAD", "Paths", "StopLoop",
    "_config", "_find", "add_git_exclude", "agent_read_tail", "agent_status", "archive_previous", "ask_yes",
    "base_state", "batch_commit_subjects", "briefing_busy_file", "briefing_file", "briefing_since",
    "briefing_view", "checkpoint_list_view", "claim_badges", "clip_words", "cmd_client",
    "cmd_panel", "cmd_run", "commit_diff", "commit_paths", "commit_summaries", "directive_plain", "dirty", "discover_goal_files",
    "experiments_view", "export_slides_html", "feed_view", "find_repo", "finding_status", "first_line_of",
    "format_note_block", "format_response", "format_status", "generate_briefing", "git", "git_head", "git_ok",
    "heading_body", "herdr",
    "herdr_attach_argv", "herdr_check", "herdr_server_argv", "herdr_server_up", "herdr_sockets",
    "herdr_status", "herdr_tested", "is_briefing_busy", "is_git", "is_html_deck", "is_worktree", "jsonl_dicts", "live_loops",
    "load_json", "load_rules", "locate", "loop_key", "main", "marker_lines", "marker_options",
    "migrate_files_v2", "migrate_v2", "milestones_diff", "milestones_parts", "milestones_problem", "mtime",
    "new_health", "newest", "notify_os", "objective_file", "parse_input", "parse_milestones",
    "parse_notes_blocks", "parse_notes_items", "parse_plan", "parse_question_options", "parse_record_lines",
    "parse_terms", "parse_wait_for", "parse_wait_log", "placed_claims", "plan_milestone", "plan_mode", "protocol_text",
    "read_live_briefing_settings", "read_marker", "read_text", "record_summary_view", "record_view", "rel", "reload_config",
    "draft_objective_amendment", "is_operational_experiment", "objective_drift", "slice_experiment_detail", "slice_experiments", "slice_records", "slice_story",
    "rename_objective", "render_claims_md", "resolve_reporter_model",
    "request", "resolve_briefing_model", "rules_dir", "rules_signature", "run_headless_turn", "save_json", "search_project", "section",
    "set_milestone_field", "set_milestone_status", "setup_logging", "shared_entries", "slides_busy_file", "slides_diff", "slides_models", "slides_reviewer_model", "slides_view",
    "slugify", "sock_alive", "sock_path", "split_note_input", "split_slides", "state_dir", "step_gist",
    "SLIDES_REWRITES", "clear_slides_job", "extract_slides_html", "format_slides_review_feedback", "generate_outline", "generate_slides",
    "outline_needs_refresh", "storyline_eras",
    "is_slides_busy", "resumable_slides_job", "review_slides_deck", "slides_job_file", "slides_progress",
    "strip_ansi", "strip_markers", "tail_file", "team_of", "wizard", "write_record",
    "available_chat_models", "installed_clis", "preflight_roles", "resolve_model_setting", "resolve_role_spec",
    "resolve_swarm_explorer_specs", "acquire_heavy_slot", "heavy_lock_command", "machine_specs_summary", "read_heavy_lock_state",
    "SwarmMixin", "diff_summary", "parse_candidate_packet", "parse_comparative_notes", "parse_max_local_heavy",
    "parse_max_local_heavy_line", "parse_swarm_approaches",
    "parse_swarm_contract", "parse_swarm_decision", "parse_swarm_spec", "remove_swarm_worktree", "render_swarm_contract",
    "code_commit", "code_context", "code_file", "code_tree",
    "CORE_GLOSSARY", "explain_term", "extract_briefing_terms", "glossary_file", "glossary_view", "merge_glossary_terms",
    "clear_plain_job", "generate_plain", "is_plain_busy", "lint_plain_piece", "lint_plain_text", "lint_request_text",
    "plain_busy_file", "plain_job_file", "plain_models", "plain_progress_pct", "plain_view", "read_live_plain_settings",
    "resumable_plain_job", "rewrite_request_plain", "strip_status_prefix",
    "audit_viz_provenance", "create_viz_job", "delete_viz", "format_viz_review_feedback", "inspect_reference", "lint_viz_text", "normalize_viz_scope",
    "parse_viz_response", "peek_file_schema", "render_viz_frame_html", "rerun_viz_data", "resolve_allowed_files", "review_viz",
    "run_extract_script", "run_extract_script_audited", "run_viz_job", "sources_stale", "starter_suggestions",
    "viz_data_catalog", "viz_dir", "viz_index_file", "viz_item_view", "viz_list_view", "viz_models", "viz_progress", "viz_reviewer_model",
]

for _k in dir(_config):
    if _k.isupper():
        globals()[_k] = getattr(_config, _k)
        __all__.append(_k)
del _k


def reload_config() -> None:
    """Reload herdr_loop_config.py and refresh exported uppercase settings on this facade."""
    _config._load_user_config()
    g = globals()
    for k in dir(_config):
        if k.isupper():
            g[k] = getattr(_config, k)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        sys.exit(130)
