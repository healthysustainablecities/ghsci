"""YAML import/export for ``ProjectConfig``.

Per ``docs/architecture/04_CONFIGURATION_MANAGEMENT.md`` "Configuration
surfaces": YAML, web forms, and the YAML editor all flow through one
validation path. The helpers here are the YAML edge of that path.

Uses ``ruamel.yaml`` (YAML 1.2) uniformly for parsing, plain export, and
annotated export so YAML 1.1 quirks (such as unquoted ``NO`` for Norway
parsing as ``False``) cannot diverge between import and export.
"""

from __future__ import annotations

import io
import json
from collections.abc import Mapping
from typing import Any

from ruamel.yaml import YAML
from ruamel.yaml.error import YAMLError

from ghsci.settings.project_config import ProjectConfig

_MAX_ANNOTATE_DEPTH = 32


class YamlParseError(ValueError):
    """Raised when YAML bytes cannot be parsed (separate from validation)."""

    code = "yaml_parse_error"


def _safe_yaml() -> YAML:
    parser = YAML(typ="safe")
    parser.default_flow_style = False
    parser.allow_unicode = True
    return parser


def project_config_from_yaml(text: str) -> ProjectConfig:
    """Parse + validate a YAML 1.2 string into a ``ProjectConfig``."""

    try:
        raw: Any = _safe_yaml().load(text) if text.strip() else None
    except (YAMLError, RecursionError) as exc:
        raise YamlParseError(str(exc)) from exc
    if raw is None:
        raise YamlParseError("empty YAML document")
    if not isinstance(raw, dict):
        raise YamlParseError("top-level YAML node must be a mapping")
    return ProjectConfig.model_validate(raw)


def _dump_yaml(payload: Any) -> str:
    """Deterministic block-style YAML 1.2: model field order (``sort_keys=False``),
    no inline flow style — diff-friendly under version control."""
    writer = _safe_yaml()
    writer.sort_base_mapping_type_on_output = False  # type: ignore[assignment]
    buffer = io.StringIO()
    writer.dump(payload, buffer)
    return buffer.getvalue()


def project_config_to_yaml(config: ProjectConfig) -> str:
    """Serialize a validated ``ProjectConfig`` to deterministic YAML."""
    return _dump_yaml(config.model_dump(mode="json", by_alias=True))


def project_config_json_to_yaml(config_json: str) -> str:
    """Render a snapshot's already-canonical JSON as YAML for export. A pasted
    link is exported without its query string (its key): a snapshot frozen
    before the server kept link keys apart still has one in its stored bytes."""
    from ghsci.settings.gtfs_links import without_link_keys

    payload: Any = json.loads(config_json)
    if isinstance(payload, dict):
        payload = without_link_keys(payload)[0]
    return _dump_yaml(payload)


# ---------------------------------------------------------------------------
# Annotated export: readable YAML for the "download / edit config as YAML"
# surface. Short comments come from a SINGLE catalog
# (``ghsci.settings.yaml_comments`` — the one place to customize them), and a
# blank line is inserted before each top-level section. Comments are advisory:
# import drops them (per 04_CONFIGURATION_MANAGEMENT.md they must not be required
# for correctness). Tolerant of PARTIAL drafts — annotates only present keys.
# ---------------------------------------------------------------------------


def _annotate(
    data: Any,
    path: str,
    comments: Mapping[str, str],
    *,
    top_level: bool,
    depth: int = 0,
) -> Any:
    """Rebuild ``data`` as ruamel ``CommentedMap``/``CommentedSeq``, attaching a
    catalog comment (keyed by dotted ``path``) before each key and a blank line
    before each top-level section."""
    from ruamel.yaml.comments import CommentedMap, CommentedSeq

    if depth > _MAX_ANNOTATE_DEPTH:
        raise ValueError(
            f"config nesting exceeds maximum annotation depth ({_MAX_ANNOTATE_DEPTH})"
        )

    if isinstance(data, dict):
        out = CommentedMap()
        # Children sit one level deeper than this map (2 spaces per level); their
        # comments must match that indent or they render flush-left.
        indent = (path.count(".") + 1) * 2 if path else 0
        for index, (key, value) in enumerate(data.items()):
            key_str = str(key)
            child_path = f"{path}.{key_str}" if path else key_str
            out[key] = _annotate(
                value, child_path, comments, top_level=False, depth=depth + 1
            )
            comment = comments.get(child_path, "")
            # A blank line before every top-level section, and before each
            # commented SUB-section (a dict / non-empty list with a comment) — so
            # e.g. sources.population / sources.osm read as separated blocks.
            # Scalar fields stay compact. The first key in a map gets no blank.
            is_section = isinstance(value, dict) or (isinstance(value, list) and value)
            need_blank = index > 0 and (top_level or (bool(comment) and is_section))
            before = ("\n" if need_blank else "") + comment
            if before:
                out.yaml_set_comment_before_after_key(key, before=before, indent=indent)
        return out
    if isinstance(data, list):
        out_seq = CommentedSeq()
        for item in data:
            out_seq.append(
                _annotate(item, path, comments, top_level=False, depth=depth + 1)
            )
        return out_seq
    return data


def project_config_to_annotated_yaml(
    data: dict[str, Any], comments: Mapping[str, str] | None = None
) -> str:
    """Render a (possibly partial) config dict as readable YAML: short comments
    from the catalog (``CONFIG_YAML_COMMENTS`` — the single place to edit them)
    plus a blank line before each top-level section."""
    from ghsci.settings.yaml_comments import CONFIG_YAML_COMMENTS

    catalog = CONFIG_YAML_COMMENTS if comments is None else comments
    annotated = _annotate(data, "", catalog, top_level=True)
    writer = YAML()  # round-trip mode: preserves order + emits comments
    writer.default_flow_style = False
    writer.allow_unicode = True
    buffer = io.StringIO()
    writer.dump(annotated, buffer)
    return buffer.getvalue()
