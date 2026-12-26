"""Local, bounded validation for the JSON Schema keywords used by bundled tools.

No schema downloads, reference resolution, or evaluation of client-supplied patterns.
External tools remain responsible for constraints outside this subset.
"""
import json
import math


class ToolProtocolError(ValueError):
    """The backend returned an unusable tool response."""


class CutOff(ValueError):
    """The token limit ended a tool call in the middle."""
    def __str__(self):
        return ("This is longer than the limit for one reply, so nothing was saved. "
                "Ask for a shorter text or for one part at a time.")


def check_choice(choice, clients, has_server):
    names = [t["function"]["name"] for t in clients or []]
    if len(names) != len(set(names)):
        raise ValueError("Duplicate client tool name")
    if isinstance(choice, dict):
        fn = choice.get("function")
        if (choice.get("type") != "function" or not isinstance(fn, dict)
                or fn.get("name") not in names):
            raise ValueError("tool_choice must name an offered client function")
    elif choice == "required" and not (names or has_server):
        raise ValueError("tool_choice requires an available tool")
    elif choice not in (None, "none", "auto", "required"):
        raise ValueError("Invalid tool_choice")


def _unique(items):
    out = {}
    for k, v in items:
        if k in out:
            raise ValueError("duplicate argument key")
        out[k] = v
    return out


def _number(s):
    value = float(s)
    if not math.isfinite(value):
        raise ValueError("expected a finite number")
    return value


def arguments(raw, schema, *, web=False):
    try:
        obj = json.loads(raw if raw != "" else "{}", object_pairs_hook=_unique,
                         parse_constant=_number, parse_float=_number)
    except (TypeError, ValueError, RecursionError) as exc:
        raise ValueError("expected valid JSON with unique keys and finite numbers") from exc
    if not isinstance(obj, dict):
        raise ValueError("expected a JSON object")
    if web:
        # Older templates emit query or a single string instead of an array.
        items = obj.get("queries", [])
        if isinstance(items, str):
            items = [items]
        if "query" in obj and isinstance(items, list):
            items = [obj.pop("query"), *items]
        obj["queries"] = items
    _validate(obj, schema, "arguments", 0)
    return obj


def _condition(obj, rule):
    """Match only presence tests and literal mode discriminators. Ignore unsupported conditions."""
    if not isinstance(rule, dict) or rule.keys() - {"required", "properties"}:
        return None
    required, props = rule.get("required", []), rule.get("properties", {})
    if not isinstance(required, list) or not all(isinstance(k, str) for k in required):
        return None
    if not isinstance(props, dict) or not all(
            isinstance(v, dict) and v.keys() == {"const"} and isinstance(v["const"], str) for v in props.values()):
        return None
    return all(k in obj for k in required) and all(k not in obj or obj[k] == v["const"] for k, v in props.items())


def _validate(value, schema, path, depth):
    if depth > 32:
        raise ValueError("tool arguments nested too deeply")
    if schema is False:
        raise ValueError(f"{path} is not allowed")
    if not isinstance(schema, dict):
        return
    kind = schema.get("type")
    types = kind if isinstance(kind, list) else [kind]
    actual = {str: "string", dict: "object", list: "array", bool: "boolean",
              type(None): "null", int: "integer", float: "number"}[type(value)]
    if kind and actual not in types and not (actual == "integer" and "number" in types):
        raise ValueError(f"{path} must be {str(kind)[:100]}")
    if isinstance(schema.get("const"), str) and value != schema["const"]:
        raise ValueError(f"{path} must be {schema['const'][:100]}")
    options = schema.get("enum")
    if isinstance(options, list) and not any(value == x and isinstance(value, bool) == isinstance(x, bool)
                                              for x in options):
        raise ValueError(f"{path} must be one of {str(options)[:200]}")
    if actual == "object":
        # Office families share a flat signature. Apply the selected mode's
        # restrictions without evaluating arbitrary client schemas or references.
        rules = schema.get("allOf")
        if isinstance(rules, list) and len(rules) <= 32:
            for rule in rules:
                if isinstance(rule, dict) and "if" in rule:
                    _validate(value, rule, path, depth + 1)
        if "if" in schema and (matches := _condition(value, schema["if"])) is not None:
            _validate(value, schema.get("then" if matches else "else"), path, depth + 1)
        choices = schema.get("anyOf")
        if isinstance(choices, list) and 0 < len(choices) <= 32:
            if all(_condition(value, choice) is False for choice in choices):
                raise ValueError(f"{path} does not match any allowed field combination")
        required = schema.get("required")
        for key in required if isinstance(required, list) else ():
            if isinstance(key, str) and key not in value:
                raise ValueError(f"{path}.{key[:80]} is required")
        props = schema.get("properties")
        props = props if isinstance(props, dict) else {}
        for key, child in value.items():
            sub = props.get(key, schema.get("additionalProperties"))
            _validate(child, sub, f"{path}.{key[:80]}", depth + 1)
    elif actual == "array":
        _bounds(len(value), schema, path, "minItems", "maxItems")
        for i, child in enumerate(value):
            _validate(child, schema.get("items"), f"{path}[{i}]", depth + 1)
    elif actual in ("integer", "number"):
        _bounds(value, schema, path, "minimum", "maximum")
    elif actual == "string":
        _bounds(len(value), schema, path, "minLength", "maxLength")


def validate(value, schema, path):
    """Raise ValueError with the field and what is wrong with it."""
    _validate(value, schema, path, 0)


def _bounds(value, schema, path, lower, upper):
    lo, hi = schema.get(lower), schema.get(upper)
    if type(lo) in (int, float) and value < lo:
        raise ValueError(f"{path} requires {lower} {lo}")
    if type(hi) in (int, float) and value > hi:
        raise ValueError(f"{path} requires {upper} {hi}")
