"""FIBO Pack v2 KnowledgeSource implementation (Layer-2a)."""

from __future__ import annotations

from pathlib import Path

from opendv.grounding.providers.fibo.acronyms import (
    FIBO_CONDITIONAL_ACRONYMS,
    FINANCIAL_ACRONYMS,
)
from opendv.grounding.providers.fibo.closure_rules import FIBO_INDIVIDUAL_TYPE_PRIORITY
from opendv.grounding.providers.fibo.loader import (
    FiboReferenceOntologyLoader,
    get_default_fibo_loader,
)
from opendv.grounding.providers.pack.knowledge_source import ReferencePackKnowledgeSource
from opendv.grounding.spi import DenseEmbedderPort


class FiboKnowledgeSource(ReferencePackKnowledgeSource):
    """Synchronous FIBO Pack v2 KnowledgeSource delegating to ReferencePackKnowledgeSource."""

    def __init__(
        self,
        loader: FiboReferenceOntologyLoader | None = None,
        *,
        pack_path: Path | str | None = None,
        pack_bytes: bytes | None = None,
        expected_sha256: str | None = None,
        verify_integrity: bool = True,
        calibration_path: Path | str | None = None,
        config_path: Path | str | None = None,
        dense_embedder: DenseEmbedderPort | None = None,
    ) -> None:
        if loader is not None:
            active_loader = loader
        elif pack_bytes is not None:
            active_loader = FiboReferenceOntologyLoader.from_bytes(
                pack_bytes, expected_sha256=expected_sha256, verify_integrity=verify_integrity
            )
        else:
            active_loader = get_default_fibo_loader(
                pack_path=pack_path,
                expected_sha256=expected_sha256,
                verify_integrity=verify_integrity,
            )
        super().__init__(
            loader=active_loader,
            expected_sha256=expected_sha256,
            verify_integrity=verify_integrity,
            calibration_path=calibration_path or Path(__file__).with_name("fibo_calibration.json"),
            config_path=config_path,
            acronyms=FINANCIAL_ACRONYMS,
            conditional_acronyms=FIBO_CONDITIONAL_ACRONYMS,
            type_priority=FIBO_INDIVIDUAL_TYPE_PRIORITY,
            inject_fibo_iso_country=True,
            dense_embedder=dense_embedder,
        )


__all__ = ["FiboKnowledgeSource"]
