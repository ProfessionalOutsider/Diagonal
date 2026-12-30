def half_screen_window_size(monitor_width: int, monitor_height: int) -> tuple[int, int]:
    try:
        width = int(monitor_width)
        height = int(monitor_height)
    except (TypeError, ValueError):
        return 1040, 680
    if width <= 0 or height <= 0:
        return 1040, 680
    return max(1, min(1220, width // 2)), max(1, min(790, height // 2))
