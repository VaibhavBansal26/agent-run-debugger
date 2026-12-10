"""Mask customer data and secrets in recorded payloads.

Two kinds of rule, applied to every dict, list and string in a payload:

* by key: the value under a key such as "email", "shippingAddress" or
  "card_number" is replaced with "[redacted]", whatever it contains;
* by pattern: inside any string, things that look like an email address, a
  payment card number, a phone number, a US social security number or an API
  key are replaced with a placeholder such as "[email]".

This catches structured data and well-formed values. It does not understand
language: a name or street address written in free text ("ship it to Dana at
12 Elm Road") is not detected.

The same class ships in the agent-run-debugger package, which has no
dependencies and so cannot import this one; a test here checks the two agree.
"""

import re

REDACTED = "[redacted]"

# Compared against the words of a key ("shippingAddress" -> shipping, address)
# and against each pair of neighbouring words joined ("api_key" -> apikey).
SENSITIVE_KEYS = frozenset("""
    password passwd pwd secret token authorization cookie apikey
    card cardnumber cvv cvc iban accountnumber routingnumber sortcode
    ssn passport taxid nationalid dob birth birthdate
    email phone mobile address street postcode zipcode zip
    firstname lastname fullname surname customername
""".split())


def _luhn_ok(digits: str) -> bool:
    total = 0
    for i, char in enumerate(reversed(digits)):
        n = int(char)
        if i % 2:
            n = n * 2 - 9 if n > 4 else n * 2
        total += n
    return total % 10 == 0


def _card(match) -> str:
    digits = re.sub(r"\D", "", match.group())
    return "[card]" if _luhn_ok(digits) else match.group()


# Order matters: secrets and emails first, so later rules do not split them.
PATTERNS = (
    (re.compile(r"\b(?:sk|pk|rk|adb)[-_][A-Za-z0-9_-]{16,}"), "[secret]"),
    (re.compile(r"\b(Bearer|Token)\s+[A-Za-z0-9._~+/=-]{16,}"), r"\1 [secret]"),
    (re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+"), "[email]"),
    # 13 to 19 digits, optionally grouped, that pass the card checksum.
    (re.compile(r"(?<![\d-])(?:\d[ -]?){12,18}\d(?![\d-])"), _card),
    (re.compile(r"(?<![\d-])\d{3}-\d{2}-\d{4}(?![\d-])"), "[ssn]"),
    # International with a leading +, or the North American 3-3-4 shape. Bare
    # runs of digits are left alone: they are usually order or tracking numbers.
    (re.compile(r"(?<![\w+])\+\d[\d\s().-]{7,16}\d(?!\d)"), "[phone]"),
    (re.compile(r"(?<![\d-])\(?\d{3}\)?[-. ]\d{3}[-. ]\d{4}(?![\d-])"), "[phone]"),
)

_WORD = re.compile(r"[A-Z]+(?![a-z])|[A-Z]?[a-z]+|\d+")


def _normalise(key: str) -> str:
    return re.sub(r"[^a-z0-9]", "", key.lower())


class Redactor:
    """`Redactor()(payload)` returns a redacted copy of the payload.

    keys      extra key names whose values are always masked, e.g. ["notes"]
    patterns  extra (regex, replacement) pairs applied to every string
    allow     key names to leave alone even though a built-in rule matches
    builtin   set False to use only your own keys and patterns
    """

    def __init__(self, keys=(), patterns=(), allow=(), builtin=True):
        self.keys = {_normalise(key) for key in keys} | (SENSITIVE_KEYS if builtin else frozenset())
        self.allow = {_normalise(key) for key in allow}
        self.patterns = (PATTERNS if builtin else ()) + tuple(
            (re.compile(pattern) if isinstance(pattern, str) else pattern, replacement)
            for pattern, replacement in patterns
        )

    def key_is_sensitive(self, key) -> bool:
        if not isinstance(key, str):
            return False
        whole = _normalise(key)
        if whole in self.allow:
            return False
        words = [word.lower() for word in _WORD.findall(key)]
        candidates = {whole, *words, *(a + b for a, b in zip(words, words[1:]))}
        return not candidates.isdisjoint(self.keys)

    def text(self, value: str) -> str:
        for pattern, replacement in self.patterns:
            value = pattern.sub(replacement, value)
        return value

    def __call__(self, value):
        if isinstance(value, str):
            return self.text(value)
        if isinstance(value, dict):
            return {
                key: REDACTED if self.key_is_sensitive(key) and item not in (None, "", [], {}) and item is not False
                and item is not True else self(item)
                for key, item in value.items()
            }
        if isinstance(value, (list, tuple)):
            return [self(item) for item in value]
        return value
