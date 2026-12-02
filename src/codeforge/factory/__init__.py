"""Task builder and spec validator for generating Harbor 0.25.0 tasks from specs."""

from codeforge.factory.builder import TaskBuildResult, build_task
from codeforge.factory.drafter import (
    DockerDraftCheckResult,
    apply_search_replace_blocks,
    draft_task,
    select_relevant_click_sections,
    select_relevant_click_sources,
    validate_draft_area,
    validate_draft_id,
    verify_draft_in_docker,
)
from codeforge.factory.spec_validator import (
    FeatureTestAnalysis,
    analyze_feature_tests,
    load_task_spec,
    render_instruction_md,
    safe_remove_tree,
    safe_resolve_child_dir,
    safe_resolve_within,
    validate_task_id,
    validate_task_spec,
)

__all__ = [
    "DockerDraftCheckResult",
    "FeatureTestAnalysis",
    "TaskBuildResult",
    "analyze_feature_tests",
    "apply_search_replace_blocks",
    "build_task",
    "draft_task",
    "load_task_spec",
    "render_instruction_md",
    "safe_remove_tree",
    "safe_resolve_child_dir",
    "safe_resolve_within",
    "select_relevant_click_sections",
    "select_relevant_click_sources",
    "validate_draft_area",
    "validate_draft_id",
    "validate_task_id",
    "validate_task_spec",
    "verify_draft_in_docker",
]
