import re
PHONE_RE = re.compile(r"^\+?\d[\d\s\-\(\)]{8,}$")

def normalize_phone(phone: str) -> str:
    return re.sub(r"\s+", " ", (phone or "").strip())

def is_valid_phone(phone: str) -> bool:
    return bool(PHONE_RE.match((phone or "").strip()))
