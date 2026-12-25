"""How photos are laid out in rows."""

# A row of whole photos keeps their shape within these limits (width / height): a
# panorama would otherwise be a thin strip, and a tall screenshot a sliver.
_MIN_RATIO, _MAX_RATIO = 0.5, 3.0


def display_ratio(width: int | None, height: int | None) -> float:
    """Width / height as rows of photos show it; square when the size is unknown."""
    if not width or not height:
        return 1.0
    return round(min(_MAX_RATIO, max(_MIN_RATIO, width / height)), 4)
