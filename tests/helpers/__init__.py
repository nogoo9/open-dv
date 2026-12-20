"""Shared V2 test doubles and helpers (strictly isolated from production src/opendv)."""

from __future__ import annotations

from tests.helpers._testkit_v2 import extract_prompt_json
from tests.helpers.archive_builder import ArchiveFixtureBuilder
from tests.helpers.fake_agy import update_fake_agy_spec, write_fake_agy_wrapper
from tests.helpers.fake_external_mcp import LoopbackFakeExternalMcpServer
from tests.helpers.fs_links import create_dir_link, remove_dir_link
from tests.helpers.mock_harness import (
    DeterministicMockHarness,
    InMemoryControlSignalReader,
    InMemoryRunCheckpointStore,
    InMemoryRunEventSink,
    InMemoryScoutToolDispatcher,
    MockFaultSpec,
    MockTurnScript,
    ModelingMockHarness,
    RecordsSourceAdapter,
    ScriptSelector,
    TurnHook,
    build_deterministic_vault_selector,
    default_for_annotation,
    synthesize_minimal_schema_instance,
    validate_candidate_with_schema,
)
from tests.helpers.secret_backends import (
    FailingKeyringBackend,
    InMemoryKeyringBackend,
    OwnerAclStateHelper,
)

__all__ = [
    "ArchiveFixtureBuilder",
    "DeterministicMockHarness",
    "FailingKeyringBackend",
    "InMemoryControlSignalReader",
    "InMemoryKeyringBackend",
    "InMemoryRunCheckpointStore",
    "InMemoryRunEventSink",
    "InMemoryScoutToolDispatcher",
    "LoopbackFakeExternalMcpServer",
    "MockFaultSpec",
    "MockTurnScript",
    "ModelingMockHarness",
    "OwnerAclStateHelper",
    "RecordsSourceAdapter",
    "ScriptSelector",
    "TurnHook",
    "build_deterministic_vault_selector",
    "create_dir_link",
    "default_for_annotation",
    "extract_prompt_json",
    "remove_dir_link",
    "synthesize_minimal_schema_instance",
    "update_fake_agy_spec",
    "validate_candidate_with_schema",
    "write_fake_agy_wrapper",
]
