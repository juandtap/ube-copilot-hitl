"""Normalización de números telefónicos y allowlist de pruebas."""

import re


def normalize_phone_number(raw: str, *, default_country_code: str = "593") -> str:
    """Normaliza un número telefónico a formato internacional solo dígitos sin `+`.

    Ejemplos (con ``default_country_code="593"``):
    - ``"0984239035"`` → ``"593984239035"``
    - ``"+593 984-239-035"`` → ``"593984239035"``
    - ``"00593984239035"`` → ``"593984239035"``
    - ``"984239035"`` → ``"593984239035"``
    - ``"593984239035"`` → ``"593984239035"``
    """
    digits = re.sub(r"\D+", "", raw or "")
    if not digits:
        return ""

    if digits.startswith("00"):
        digits = digits[2:]

    cc = re.sub(r"\D+", "", default_country_code) or "593"

    # Formato local Ecuador con 0 inicial (ej. 0984239035 -> 593984239035)
    if digits.startswith("0") and len(digits) == 10:
        return f"{cc}{digits[1:]}"

    # Formato móvil local sin 0 ni código de país (ej. 984239035 -> 593984239035)
    if not digits.startswith(cc) and len(digits) == 9 and digits.startswith("9"):
        return f"{cc}{digits}"

    return digits


def parse_allowlist(raw: str, *, default_country_code: str = "593") -> frozenset[str]:
    """Convierte ``ALLOWED_TEST_NUMBERS`` (separado por comas/espacios) en conjunto normalizado."""
    if not raw or not raw.strip():
        return frozenset()
    tokens = re.split(r"[,;\s]+", raw.strip())
    normalized = {
        normalize_phone_number(token, default_country_code=default_country_code)
        for token in tokens
        if token.strip()
    }
    return frozenset(item for item in normalized if item)
