"""``contracts/web-client/openapi.ts``: the web app's typed client, types only.

Emits openapi-typescript-shaped ``paths`` / ``components`` / ``operations`` interfaces for the
whitelisted operations below and every schema they reference, from the same OpenAPI document
as ``contracts/openapi.json``. Types only: the web app imports them with ``import type``
(``apps/demo/src/shared/api``), so nothing outside ``apps/demo`` is bundled. Deterministic:
no timestamp, the document's own key order, so a second run gives the same bytes.

To let the web app call another operation, add its ``operationId`` (from
``contracts/openapi.json``) to ``OPERATIONS`` and run ``python scripts/contracts/generate.py``.
"""

from __future__ import annotations

import importlib.util
import json
import re
from pathlib import Path
from typing import Any

OUTPUT = "web-client/openapi.ts"

#: operationIds the web app reads through ``apps/demo/src/shared/api``; one line per operation.
OPERATIONS: tuple[str, ...] = ("get_current_shop_sync_status_v1_shops_me_sync_status_get",)

HEADER = (
    "// generated — do not edit.\n"
    "// Regenerate: python scripts/contracts/generate.py"
    " (producer: scripts/contracts/producers/web_client.py)\n"
    "// Source: the backend OpenAPI document (contracts/openapi.json), whitelisted operations.\n"
)

_METHODS = ("get", "put", "post", "delete", "patch")
_PARAM_LOCATIONS = ("path", "query", "header", "cookie")
_IDENT = re.compile(r"^[A-Za-z_$][A-Za-z0-9_$]*$")
_REF = "#/components/schemas/"
_INDENT = "  "


def load_openapi() -> dict:
    """The same document the ``openapi`` producer writes to ``contracts/openapi.json``."""
    path = Path(__file__).resolve().parent / "openapi.py"
    spec = importlib.util.spec_from_file_location("contracts_producer_openapi_for_web", path)
    if spec is None or spec.loader is None:
        raise ImportError(f"cannot load producer {path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.build()


def build() -> str:
    return build_from(load_openapi())


def _key(name: str | int) -> str:
    text = str(name)
    if isinstance(name, int) or text.isdigit() or _IDENT.match(text):
        return text
    return json.dumps(text, ensure_ascii=False)


def _ref_name(ref: str) -> str:
    if not ref.startswith(_REF):
        raise ValueError(f"unsupported $ref {ref}")
    return ref[len(_REF) :]


def _schema_ref(name: str) -> str:
    return f'components["schemas"][{json.dumps(name, ensure_ascii=False)}]'


def _ts(schema: Any, level: int) -> str:
    """The TypeScript type for one JSON schema, nested blocks indented from ``level``."""
    if not isinstance(schema, dict):
        return "unknown"
    if "$ref" in schema:
        return _schema_ref(_ref_name(schema["$ref"]))
    if "const" in schema:
        return json.dumps(schema["const"], ensure_ascii=False)
    if "enum" in schema:
        return " | ".join(json.dumps(v, ensure_ascii=False) for v in schema["enum"])
    for combiner, joiner in (("anyOf", " | "), ("oneOf", " | "), ("allOf", " & ")):
        if combiner in schema:
            parts = [_ts(s, level) for s in schema[combiner]]
            return joiner.join(f"({p})" if (" | " in p or " & " in p) else p for p in parts)
    kind = schema.get("type")
    if isinstance(kind, list):
        return " | ".join(_ts({**schema, "type": k}, level) for k in kind)
    if kind == "string":
        return "string"
    if kind in ("integer", "number"):
        return "number"
    if kind == "boolean":
        return "boolean"
    if kind == "null":
        return "null"
    if kind == "array":
        return f"Array<{_ts(schema.get('items'), level)}>"
    if kind == "object" or "properties" in schema:
        properties = schema.get("properties") or {}
        if not properties:
            extra = schema.get("additionalProperties")
            value = _ts(extra, level) if isinstance(extra, dict) else "unknown"
            return f"Record<string, {value}>"
        required = set(schema.get("required") or ())
        fields = [
            (f"{_key(name)}{'' if name in required else '?'}", _ts(sub, level + 1))
            for name, sub in properties.items()
        ]
        return _block(fields, level)
    return "unknown"


def _block(fields: list[tuple[str, str]], level: int) -> str:
    pad = _INDENT * (level + 1)
    lines = ["{", *(f"{pad}{name}: {value};" for name, value in fields), f"{_INDENT * level}}}"]
    return "\n".join(lines)


def _refs(node: Any, found: set[str]) -> None:
    if isinstance(node, dict):
        ref = node.get("$ref")
        if isinstance(ref, str):
            found.add(_ref_name(ref))
        for value in node.values():
            _refs(value, found)
    elif isinstance(node, list):
        for value in node:
            _refs(value, found)


def _operation(op: dict, level: int) -> str:
    fields: list[tuple[str, str]] = []
    params = op.get("parameters") or []
    groups: list[tuple[str, str]] = []
    for location in _PARAM_LOCATIONS:
        members = [p for p in params if p.get("in") == location]
        if members:
            body = [
                (
                    f"{_key(p['name'])}{'' if p.get('required') else '?'}",
                    _ts(p.get("schema"), level + 3),
                )
                for p in members
            ]
            groups.append((location, _block(body, level + 2)))
    if groups:
        fields.append(("parameters", _block(groups, level + 1)))
    request = (op.get("requestBody") or {}).get("content") or {}
    if request:
        content = [
            (_key(mime), _ts(media.get("schema"), level + 3)) for mime, media in request.items()
        ]
        body_key = "requestBody" if op["requestBody"].get("required") else "requestBody?"
        fields.append((body_key, _block([("content", _block(content, level + 2))], level + 1)))
    responses: list[tuple[str, str]] = []
    for status, response in (op.get("responses") or {}).items():
        content = (response or {}).get("content") or {}
        media = [(_key(mime), _ts(m.get("schema"), level + 4)) for mime, m in content.items()]
        inner = [("content", _block(media, level + 3))] if media else [("content", "never")]
        responses.append((_key(status), _block(inner, level + 2)))
    fields.append(("responses", _block(responses, level + 1)))
    return _block(fields, level)


def build_from(doc: dict) -> str:
    """The TypeScript source for ``OPERATIONS`` in ``doc`` (an OpenAPI 3 document)."""
    picked: list[tuple[str, str, str, dict]] = []  # (operation id, path, method, operation)
    for path, item in doc.get("paths", {}).items():
        for method in _METHODS:
            op = item.get(method)
            if isinstance(op, dict) and op.get("operationId") in OPERATIONS:
                picked.append((op["operationId"], path, method, op))
    missing = sorted(set(OPERATIONS) - {p[0] for p in picked})
    if missing:
        raise ValueError(f"whitelisted operations not in the OpenAPI document: {missing}")
    picked.sort(key=lambda p: OPERATIONS.index(p[0]))

    schemas = doc.get("components", {}).get("schemas", {})
    names: set[str] = set()
    _refs([p[3] for p in picked], names)
    pending = sorted(names)
    while pending:
        nested: set[str] = set()
        _refs(schemas[pending.pop()], nested)
        for name in sorted(nested - names):
            names.add(name)
            pending.append(name)

    by_path: dict[str, list[tuple[str, str]]] = {}
    for op_id, path, method, _ in picked:
        by_path.setdefault(path, []).append(
            (method, f"operations[{json.dumps(op_id, ensure_ascii=False)}]")
        )
    path_fields = [(_key(path), _block(ops, 1)) for path, ops in by_path.items()]
    schema_fields = [(_key(name), _ts(schemas[name], 2)) for name in sorted(names)]
    operation_fields = [(_key(op_id), _operation(op, 1)) for op_id, _, _, op in picked]

    parts = [
        HEADER,
        f"export interface paths {_block(path_fields, 0)}\n",
        f"export interface components {_block([('schemas', _block(schema_fields, 1))], 0)}\n",
        f"export interface operations {_block(operation_fields, 0)}\n",
    ]
    return "\n".join(parts)
