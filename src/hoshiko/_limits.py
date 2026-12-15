"""Runtime limits. Every queue and buffered body has a finite default."""

from __future__ import annotations

from dataclasses import dataclass, fields

KIB = 1024
MIB = 1024 * KIB


@dataclass(frozen=True)
class Limits:
    # Process counts.
    http_workers: int = 1
    executors: int = 1
    # HTTP admission.
    max_admitted_http: int = 1024
    max_request_body: int = 1 * MIB
    max_response_body: int = 1 * MIB
    max_header_bytes: int = 64 * KIB
    max_header_count: int = 100
    # Object queues.
    max_object_queue: int = 1024
    max_global_object_queue: int = 8192
    queue_deadline: float = 30.0
    invocation_deadline: float = 30.0
    # Object ownership and caching.
    lock_wait: float = 10.0
    max_cached_objects_per_executor: int = 64
    idle_eviction: float = 60.0
    # SQL.
    max_sql_length: int = 100 * KIB
    max_sql_params: int = 100
    busy_timeout_ms: int = 5000
    # Shared databases.
    max_database_queue: int = 1024
    statement_deadline: float = 10.0
    max_result_rows: int = 10_000
    max_result_bytes: int = 8 * MIB
    # Deployment activation.
    drain_deadline: float = 30.0
    # Object names: maximum encoded UTF-8 length in bytes.
    max_object_name_bytes: int = 1024

    def validate(self) -> None:
        for f in fields(self):
            value = getattr(self, f.name)
            if value <= 0:
                raise ValueError(f"limit {f.name} must be positive, got {value!r}")

    def to_dict(self) -> dict:
        return {f.name: getattr(self, f.name) for f in fields(self)}

    @classmethod
    def from_dict(cls, data: dict) -> "Limits":
        known = {f.name for f in fields(cls)}
        return cls(**{k: v for k, v in data.items() if k in known})


DEFAULT_LIMITS = Limits()
