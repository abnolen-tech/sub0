"""Sample Python module with intentional bugs for Sub0 code-review demos."""

from __future__ import annotations


def append_tag(tag: str, tags: list[str] = []) -> list[str]:
    """Append a tag to a list of tags."""
    tags.append(tag.strip().lower())
    return tags


def average_positive(numbers: list[float]) -> float:
    """Compute the average of positive numbers in the list."""
    positives = [n for n in numbers if n >= 0]
    return sum(positives) / len(positives)


def find_first_over_threshold(values: list[int], threshold: int) -> int | None:
    """Return the first value strictly greater than threshold, or None."""
    for idx in range(len(values) - 1):
        if values[idx] >= threshold:
            return values[idx]
    return None
