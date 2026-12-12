"""Conservative syntax-only decoder for structured LLM stage responses.

Never repair stored artifacts, infer values, coerce types, or change schemas.
"""
import json
import re


def unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"Duplicate JSON key: {key}")
        result[key] = value
    return result


def _constant(value):
    raise ValueError(f"Invalid JSON constant: {value}")


def _loads(text):
    return json.loads(text, object_pairs_hook=unique_object, parse_constant=_constant)


# Tokenize complete JSON strings and primitives without editing their contents.
_TOKEN = re.compile(r'\s+|"(?:[^"\\\x00-\x1f]|\\(?:["\\/bfnrt]|u[0-9a-fA-F]{4}))*"|'
                    r'-?(?:0|[1-9][0-9]*)(?:\.[0-9]+)?(?:[eE][+-]?[0-9]+)?|'
                    r'true|false|null|[{}\[\]:,]')


def _tokens(text):
    position = 0
    tokens = []
    while position < len(text):
        match = _TOKEN.match(text, position)
        if not match:
            raise ValueError("Unrecognized or incomplete JSON token")
        token = match.group()
        if not token.isspace():
            if tokens and position and not text[position - 1].isspace():
                previous = tokens[-1]
                if (previous[-1].isalnum() and token[0] in "-0123456789tfn"):
                    raise ValueError("Adjacent primitive tokens are ambiguous")
            tokens.append(token)
        position = match.end()
    return tokens


def _repair(text):
    """Insert missing separators/closing delimiters; remove trailing commas.

    Strings and primitive tokens are immutable. Reject missing values, mismatched
    brackets, unescaped quotes, and ambiguous non-JSON content.
    """
    tokens = _tokens(text)
    if not tokens or tokens[0] not in ("{", "["):
        raise ValueError("Expected a JSON container")
    output, stack, edits = [], [], []

    def value(token):
        return token in ("{", "[", "true", "false", "null") or token.startswith('"') or token[0] in "-0123456789"

    def start(token):
        output.append(token)
        if token == "{":
            stack.append(["}", "key_or_end"])
        elif token == "[":
            stack.append(["]", "value_or_end"])

    start(tokens[0])
    for token in tokens[1:]:
        if not stack:
            raise ValueError("Unexpected content after JSON root")
        frame = stack[-1]
        close, state = frame
        if token == close:
            if state in ("key", "value_after_comma"):
                output.pop()
                edits.append("trailing_comma")
            elif state not in ("key_or_end", "value_or_end", "after"):
                raise ValueError("Incomplete JSON member")
            output.append(token)
            stack.pop()
            continue
        if state == "after":
            if token == ",":
                output.append(token)
                frame[1] = "key" if close == "}" else "value_after_comma"
                continue
            if (close == "}" and token.startswith('"')) or (close == "]" and value(token)):
                output.append(",")
                edits.append("missing_comma")
                state = "key" if close == "}" else "value_after_comma"
            else:
                raise ValueError("Unexpected JSON separator")
        if state in ("key", "key_or_end"):
            if not token.startswith('"'):
                raise ValueError("Expected JSON property name")
            output.append(token)
            frame[1] = "colon"
        elif state == "colon":
            if token != ":":
                raise ValueError("Expected JSON colon")
            output.append(token)
            frame[1] = "value"
        elif state in ("value", "value_or_end", "value_after_comma"):
            if not value(token):
                raise ValueError("Expected complete JSON value")
            frame[1] = "after"
            start(token)
        else:
            raise ValueError("Unexpected JSON token")
    while stack:
        close, state = stack.pop()
        # Do not turn an unfinished key/value or an empty unfinished container
        # into invented data. Only close a container with complete members.
        if state != "after":
            raise ValueError("Incomplete JSON container")
        output.append(close)
        edits.append("missing_closer")
    if not edits:
        raise ValueError("No supported JSON syntax correction")
    return "".join(output), edits


def decode(raw, *, stage):
    if not isinstance(raw, str):
        return raw
    try:
        return _loads(raw)
    except json.JSONDecodeError as original:
        try:
            repaired, edits = _repair(raw)
            result = _loads(repaired)
        except ValueError as error:
            raise original from error
        print(f"JSON syntax repaired: {stage} ({', '.join(edits)})", flush=True)
        return result
