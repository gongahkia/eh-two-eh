"""Recorded edits and their oracle for the three-tool selection comparison."""

SHARED = b"left=0\n# 1\n# 2\n# 3\n# 4\n# 5\n# 6\n# 7\nright=0\n"
EDITS = (
    SHARED.replace(b"left=0", b"left=1"),
    SHARED.replace(b"right=0", b"right=2"),
    SHARED.replace(b"left=0", b"left=3"),
)
MERGED = EDITS[0].replace(b"right=0", b"right=2")
