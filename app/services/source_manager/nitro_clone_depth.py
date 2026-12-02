"""Validated S3 Git history-depth policy."""


def clone_depth_arguments(
    depth: int,
    *,
    revision_kind: str,
) -> list[str]:
    """Return Git clone options without modifying repository metadata."""

    if type(depth) is not int or depth < 0:
        raise ValueError("Invalid Git clone depth.")

    if type(revision_kind) is not str:
        raise ValueError("Invalid Git revision kind.")

    if revision_kind not in {
        "default",
        "branch",
        "tag",
        "commit",
    }:
        raise ValueError("Invalid Git revision kind.")

    if depth == 0 or revision_kind == "commit":
        return []

    return [f"--depth={depth}"]
