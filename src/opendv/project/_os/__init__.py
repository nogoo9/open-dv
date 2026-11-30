"""Layer-2 OS ACL, locking, WAL safety, host ID, and tri-state liveness primitives."""

from __future__ import annotations

from opendv.project._os.acl import (
    atomic_write_bytes,
    atomic_write_text,
    open_staged_file_no_follow,
    replace_with_retry,
    set_owner_only_permissions,
    verify_owner_only_permissions,
)
from opendv.project._os.locks import locked_file_access
from opendv.project._os.proc_fs import (
    ProcessLiveness,
    check_wal_filesystem_safe,
    current_process_start_ts,
    default_user_state_dir,
    get_process_start_ts,
    is_process_instance_alive,
    local_host_id,
    parse_linux_proc_stat,
    probe_process_liveness,
)

__all__ = [
    "ProcessLiveness",
    "atomic_write_bytes",
    "atomic_write_text",
    "check_wal_filesystem_safe",
    "current_process_start_ts",
    "default_user_state_dir",
    "get_process_start_ts",
    "is_process_instance_alive",
    "local_host_id",
    "locked_file_access",
    "open_staged_file_no_follow",
    "parse_linux_proc_stat",
    "probe_process_liveness",
    "replace_with_retry",
    "set_owner_only_permissions",
    "verify_owner_only_permissions",
]
