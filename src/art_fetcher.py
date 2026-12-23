"""Museum adapter registry and the seeds that make adapter requests reproducible."""

import random
import os
import hashlib
import secrets
from dataclasses import dataclass
from src.museums import (
    AICAdapter,
    ClevelandAdapter,
    EuropeanaAdapter,
    MetAdapter,
    MiaAdapter,
    RijksmuseumAdapter,
    SMKAdapter,
    SmithsonianAdapter,
    VAMAdapter,
    WellcomeAdapter,
)

SELECTION_SEED_ENV = "ARTFOLIO_SELECTION_SEED"


def get_museum_adapters():
    """Return the trusted museum adapter registry used by every art pipeline."""
    return [
        AICAdapter(),
        ClevelandAdapter(),
        MetAdapter(),
        RijksmuseumAdapter(),
        SMKAdapter(),
        MiaAdapter(),
        VAMAdapter(),
        WellcomeAdapter(),
        SmithsonianAdapter(),
        EuropeanaAdapter(),
    ]


def _museum_adapters():
    """Compatibility hook retained for target-side tests and callers."""
    return get_museum_adapters()


@dataclass(frozen=True)
class SelectionRunSeed:
    value: str
    source: str

    @property
    def fingerprint(self) -> str:
        return hashlib.sha256(self.value.encode("utf-8")).hexdigest()[:12]


def resolve_selection_run_seed(
    environment: dict[str, str] | None = None,
    entropy_source=secrets.token_hex,
) -> SelectionRunSeed:
    """Resolve a per-selection seed without changing global random state."""
    environment = os.environ if environment is None else environment
    explicit_seed = environment.get(SELECTION_SEED_ENV, "").strip()
    if explicit_seed:
        return SelectionRunSeed(explicit_seed, "explicit")

    github_run_id = environment.get("GITHUB_RUN_ID", "").strip()
    if github_run_id:
        return SelectionRunSeed(github_run_id, "github_run")

    return SelectionRunSeed(entropy_source(16), "local")


def derive_selection_rng(run_seed: str, namespace: str) -> random.Random:
    """Build an isolated, reproducible RNG without changing global state."""
    material = f"{run_seed}\x1f{namespace}".encode("utf-8")
    stable_seed = int.from_bytes(hashlib.sha256(material).digest(), "big")
    return random.Random(stable_seed)


def _museum_adapter_rng(
    selection_run_seed: SelectionRunSeed,
    source_id: str,
    stage_name: str,
    query: str | None,
) -> random.Random:
    """Derive one adapter-local RNG for a logical candidate-pool request."""
    namespace = f"museum:{source_id}:stage:{stage_name}:query:{query or ''}"
    return derive_selection_rng(selection_run_seed.value, namespace)
