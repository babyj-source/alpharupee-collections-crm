"""Read-only look at the LOS MongoDB. Helpers for `manage.py los_discover`: collection shapes (field names and
types only, never values) and the distinct values of one non-personal field (the stage / status words)."""
import re

# A field whose name contains one of these words is never read by `--values`: it can hold a person's data.
SENSITIVE_WORDS = {
    "pan", "aadhaar", "aadhar", "uid", "phone", "mobile", "email", "mail", "name", "dob", "birth", "address",
    "pincode", "account", "acct", "ifsc", "upi", "selfie", "photo", "image", "url", "link", "token", "otp",
    "password", "secret", "signature", "ip", "device", "lat", "lng", "location", "salary", "income", "employer",
}
_PATH = re.compile(r"^[A-Za-z0-9_.]{1,80}$")
MAX_DEPTH = 3


class LosNotConfigured(Exception):
    pass


def is_sensitive(path):
    """True when any word in the field path (split on . _ and camelCase) is a personal-data word."""
    words = set()
    for part in re.split(r"[._]", path):
        for w in re.findall(r"[A-Z]?[a-z]+|[A-Z]+(?![a-z])|\d+", part):
            words.add(w.lower())
    lowered = path.lower()
    return bool(words & SENSITIVE_WORDS) or any(w in lowered for w in ("aadhaar", "aadhar", "mobile", "password", "phone"))


def valid_path(path):
    return bool(_PATH.match(path or "")) and ".." not in path and not path.startswith(("$", "."))


def field_types(doc, prefix="", out=None, depth=0, max_depth=MAX_DEPTH):
    """{field path: {type names}} for one document. Arrays of objects are shown as `path[].child`."""
    out = {} if out is None else out
    for key, val in doc.items():
        path = f"{prefix}{key}"
        if isinstance(val, dict):
            out.setdefault(path, set()).add("object")
            if depth < max_depth:
                field_types(val, path + ".", out, depth + 1, max_depth)
        elif isinstance(val, list):
            out.setdefault(path, set()).add("list")
            first = next((x for x in val if isinstance(x, dict)), None)
            if first is not None and depth < max_depth:
                field_types(first, path + "[].", out, depth + 1, max_depth)
        else:
            out.setdefault(path, set()).add(type(val).__name__)
    return out


def shape(docs, max_depth=MAX_DEPTH):
    """Merge many documents: {path: (how many documents have it, sorted type names)}."""
    seen, types = {}, {}
    for d in docs:
        for path, tset in field_types(d, max_depth=max_depth).items():
            seen[path] = seen.get(path, 0) + 1
            types.setdefault(path, set()).update(tset)
    return {p: (seen[p], sorted(types[p])) for p in sorted(seen)}


def client(uri, timeout_ms=10000):
    from pymongo import MongoClient

    if not uri:
        raise LosNotConfigured("LOS_MONGO_URI is empty")
    return MongoClient(uri, serverSelectionTimeoutMS=timeout_ms, connectTimeoutMS=timeout_ms, socketTimeoutMS=60000,
                       retryWrites=False, appname="alpharupee-crm-readonly")
