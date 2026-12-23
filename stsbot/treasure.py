"""Treasure rooms: find the relics shown in the open chest (one or several) so each can be hovered and read.

The open chest is dark; relics float above it in a row at about 43% of the window height, drawn in
bright colours. Gold coins spill lower down, so the search band stops above them.
"""

from __future__ import annotations

import cv2
import numpy as np

BAND = (0.25, 0.75, 0.30, 0.52)  # x0, x1, y0, y1 (fractions of the window)
MIN_AREA = 0.0006  # of the window: a relic icon is about 0.03 x 0.05 of it
MAX_AREA = 0.02


def find_relics(img: np.ndarray) -> list[tuple[float, float]]:
    """Centres of the relic icons in the open chest, left to right."""
    H, W = img.shape[:2]
    x0, x1, y0, y1 = (int(BAND[0] * W), int(BAND[1] * W), int(BAND[2] * H), int(BAND[3] * H))
    hsv = cv2.cvtColor(img[y0:y1, x0:x1], cv2.COLOR_BGR2HSV)
    # Bright and colourful, or very bright: the chest, roots and banner are dark or dull.
    mask = (((hsv[..., 1] > 80) & (hsv[..., 2] > 110)) | (hsv[..., 2] > 200)).astype(np.uint8)
    mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, np.ones((9, 9), np.uint8))
    mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, np.ones((5, 5), np.uint8))
    n, _, stats, cent = cv2.connectedComponentsWithStats(mask)
    out = []
    for i in range(1, n):
        area = stats[i, cv2.CC_STAT_AREA] / (W * H)
        w, h = stats[i, cv2.CC_STAT_WIDTH], stats[i, cv2.CC_STAT_HEIGHT]
        if MIN_AREA < area < MAX_AREA and 0.4 < w / max(1, h) < 2.5:
            out.append(((x0 + cent[i][0]) / W, (y0 + cent[i][1]) / H))
    # Merge pieces of one icon that came apart (closer than an icon's width).
    merged: list[tuple[float, float]] = []
    for p in sorted(out):
        if merged and abs(p[0] - merged[-1][0]) < 0.03 and abs(p[1] - merged[-1][1]) < 0.05:
            merged[-1] = ((merged[-1][0] + p[0]) / 2, (merged[-1][1] + p[1]) / 2)
        else:
            merged.append(p)
    return merged


def closed_chest(img: np.ndarray, any_colour: bool = False) -> bool:
    """The closed chest of a treasure room (also behind a "?" room): black at the sides, the green chest
    in the middle. Measured on saved screens: edges about 0, middle about (B 22, G 40, R 29).
    any_colour: something stands in the middle; for a "?" room without text (the mossy chest of act 2, run 21)."""
    H, W = img.shape[:2]
    g = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    sides = np.concatenate([g[int(0.2 * H):int(0.8 * H), :int(0.12 * W)].ravel(),
                            g[int(0.2 * H):int(0.8 * H), int(0.88 * W):].ravel()]).mean()
    b, gr, r = img[int(0.35 * H):int(0.8 * H), int(0.3 * W):int(0.7 * W)].reshape(-1, 3).mean(axis=0)
    return sides < 1.5 and gr > 12 if any_colour else sides < 1.5 and 33 < gr < 48 and gr > b + 8 and gr > r + 5
