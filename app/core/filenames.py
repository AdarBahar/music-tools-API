"""File name helpers"""

import uuid


def truncate_utf8(text: str, max_bytes: int) -> str:
    """Cut text to at most max_bytes of UTF-8, and keep complete characters.

    Linux file systems limit one name to 255 bytes, not 255 characters.
    A CJK or Hebrew character uses 2 to 4 bytes.
    """
    if max_bytes <= 0:
        return ""
    return text.encode("utf-8")[:max_bytes].decode("utf-8", errors="ignore")


def display_name(stored_name: str, file_id: str) -> str:
    """Remove the "<file_id> - " storage prefix from the name the user sees."""
    file_id = str(uuid.UUID(file_id))  # the stored name has the canonical form
    if not stored_name.startswith(file_id):
        return stored_name
    name = stored_name[len(file_id):].lstrip(" -")
    if not name or name.startswith("."):
        name = f"audio{name}"
    return name
