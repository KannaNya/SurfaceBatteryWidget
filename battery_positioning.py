"""Pure geometry for taskbar attachment, including auto-hide edges."""


def attached_position(work, monitor, taskbar, size, right_margin, overlap, clock_left=None):
    left, top, right, bottom = monitor
    width, height = size
    x = (clock_left if clock_left is not None else work[2] - right_margin) - width
    y = work[3] - height + overlap
    if taskbar:
        bl, bt, br, bb = taskbar
        if br - bl >= bb - bt:
            # Clamp auto-hidden taskbars to their expanded monitor edge.
            if (bt + bb) / 2 >= (top + bottom) / 2:
                y = min(bt, bottom) - height + overlap
            else:
                y = max(bb, top) - overlap
        elif (bl + br) / 2 >= (left + right) / 2:
            x = min(bl, right) - width + overlap
        else:
            x = max(br, left) - overlap
    return (max(left, min(x, right - width)), max(top, min(y, bottom - height)))
