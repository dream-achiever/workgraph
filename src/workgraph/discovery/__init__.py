# SPDX-License-Identifier: Apache-2.0
"""Repository discovery: scan, registry, and ``.git`` FS observation."""

from __future__ import annotations

from workgraph.discovery.groups import (
    GroupSuggestion,
    RepoGroup,
    RepoGroupMember,
    RepoGroupStore,
    accept_suggestion,
    find_suggestion,
    origin_identity,
    read_origin_url,
    remote_namespace,
    repo_key_for_path,
    same_origin_name_pairs,
    same_origin_suppression_note,
    suggest_groups,
)
from workgraph.discovery.models import (
    JOB_KIND_REPO_SYNC,
    DiscoveredRepo,
    GitPathKind,
    Repository,
    RepoStatus,
    classify_git_relative,
    coalesce_key_for,
    fingerprint_git_dir,
    is_observe_only_git_relative,
    is_watched_git_relative,
    resolve_common_git_dir,
    resolve_git_dir,
)
from workgraph.discovery.scanner import scan_root, scan_roots
from workgraph.discovery.service import (
    EVENT_REPO_DISCOVERED,
    EVENT_REPO_GIT_CHANGED,
    EVENT_REPO_MISSING,
    EVENT_REPO_RELOCATED,
    DiscoveryService,
    build_discovery_service,
)
from workgraph.discovery.store import RepoStore
from workgraph.discovery.watcher import (
    GitStateWatch,
    ManualGitStateWatch,
    WatchdogGitStateWatch,
)

__all__ = [
    "EVENT_REPO_DISCOVERED",
    "EVENT_REPO_GIT_CHANGED",
    "EVENT_REPO_MISSING",
    "EVENT_REPO_RELOCATED",
    "JOB_KIND_REPO_SYNC",
    "DiscoveredRepo",
    "DiscoveryService",
    "GitPathKind",
    "GitStateWatch",
    "GroupSuggestion",
    "ManualGitStateWatch",
    "RepoGroup",
    "RepoGroupMember",
    "RepoGroupStore",
    "RepoStatus",
    "RepoStore",
    "Repository",
    "WatchdogGitStateWatch",
    "accept_suggestion",
    "build_discovery_service",
    "classify_git_relative",
    "coalesce_key_for",
    "find_suggestion",
    "fingerprint_git_dir",
    "is_observe_only_git_relative",
    "is_watched_git_relative",
    "origin_identity",
    "read_origin_url",
    "remote_namespace",
    "repo_key_for_path",
    "resolve_common_git_dir",
    "resolve_git_dir",
    "same_origin_name_pairs",
    "same_origin_suppression_note",
    "scan_root",
    "scan_roots",
    "suggest_groups",
]
