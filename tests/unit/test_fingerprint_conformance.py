"""The reuse-key ↔ detailed-fingerprint invariant, as a gate instead of prose.

``_reuse_key`` promises: "Every signal the detailed fingerprint hashes has an
identity term here." Today that invariant is maintained by hand across two
modules (~700 LOC); a new input kind or a new resolved-input signal added to
``_input_fingerprint`` but not ``_reuse_key`` silently serves stale results —
the exact failure the whole mechanism exists to prevent (a stable key must
mean genuinely-unchanged inputs).

These tests do not re-test either module's behaviour (``test_reuse_key.py``
does that). They freeze the two enumerations both modules dispatch over, so
extending either one fails HERE first, with instructions, forcing the
handle-or-bail decision to be made in BOTH places on purpose.
"""

from __future__ import annotations

import typing

import pytest

from ghsci.indicators._input_resolver import _ResolvedInput
from ghsci.indicators.idl import (
    AssetInput,
    FeatureAttributeInput,
    FeatureInput,
    IndicatorResultInput,
    InputBase,
    ObservationInput,
    ParameterInput,
)

pytestmark = pytest.mark.unit

# The declared-input kinds `_reuse_key._compute` digests with an identity term
# (its isinstance chain), mirrored by the projection/row/upstream branches of
# `_input_fingerprint.compute_input_fingerprint`.
HANDLED_KINDS = {
    FeatureInput,
    ObservationInput,
    FeatureAttributeInput,
    IndicatorResultInput,
}

# Kinds BOTH sides deliberately do not fingerprint: the planner drops
# indicators declaring them before the worker runs (they are IDL-declared but
# unsupported), and `_reuse_key` bails to `_Unsupported("unknown_input_kind")`
# on anything outside HANDLED_KINDS — the safe direction.
BAIL_KINDS = {AssetInput, ParameterInput}

# `_ResolvedInput` fields that carry identity into the detailed fingerprint,
# with the reuse-key term covering the same signal:
#   data                → per-alias row/values/attribute digests
#   relationships       → relationship-lineage digest (+ parent row digest)
#   weight_observations → weight observation lineage digest
#   weight_multipliers  → coverage-multiplier values digest
#   upstream_result_set → the upstream's values digest, or its
#                         (result_set_id, input_fingerprint) pair when it
#                         recorded none (both sides: upstream_identity)
#   database_digests    → repository digests (pushdowns; same digests the
#                         reuse key reads directly)
IDENTITY_FIELDS = {
    "data",
    "relationships",
    "weight_observations",
    "weight_multipliers",
    "upstream_result_set",
    "database_digests",
}

# Explicitly identity-FREE fields. `strategy` is telemetry by contract — its
# own docstring says compute_input_fingerprint reads named fields precisely so
# adding it did not perturb any cached result.
NON_IDENTITY_FIELDS = {"strategy"}

_GATE_MESSAGE = (
    "You extended one side of the fingerprint pair. Before updating this "
    "test, make the matching decision in BOTH modules: add the identity term "
    "to _reuse_key._compute AND the corresponding signal to "
    "_input_fingerprint.compute_input_fingerprint, or make the new shape bail "
    "(reuse key → _Unsupported; planner → drop). A signal hashed by only one "
    "side lets a stale cached result be served as current."
)


def test_every_input_kind_is_classified_handled_or_bail() -> None:
    union, _field = typing.get_args(InputBase)
    declared = set(typing.get_args(union))
    assert declared == HANDLED_KINDS | BAIL_KINDS, _GATE_MESSAGE
    # A kind must never be both.
    assert not (HANDLED_KINDS & BAIL_KINDS)


def test_every_resolved_input_field_is_classified() -> None:
    fields = set(_ResolvedInput.__dataclass_fields__)
    assert fields == IDENTITY_FIELDS | NON_IDENTITY_FIELDS, _GATE_MESSAGE
    assert not (IDENTITY_FIELDS & NON_IDENTITY_FIELDS)
