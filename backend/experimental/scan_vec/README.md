# scan_vec - native-resolution vectorization of scanned plans (experimental)

Worked out on one real land-survey scan job; **job-specific ids and seeds are still hard-coded**
(the scan and geodatabase paths come from `SCAN_VEC_PDF` / `SCAN_VEC_GDB`) - it documents the method, it is not yet a reusable tool.

Pipeline (all at the scan's native 300 dpi, ~0.13 ft/px):

1. `nv.py` - ink mask, ridge fitting of a stroke, ink extents.
2. Calibration: the 7 parcel corners are measured by fitting each boundary leg (ridge fit) and intersecting;
   affine fit to the COGO corners (RMS 0.22 ft). Measured corners were 2-6 px off hand-read ones.
3. `atlas.py` - skeleton -> Hough -> merge collinear (dashed lines become one) -> refit on skeleton pixels:
   a numbered atlas of every long straight stroke (a second, low-threshold atlas does faint grey lines).
4. `match.py` / `vec2.py` - match rough guide polylines to atlas lines (or pick explicit id chains), corners = line
   intersections, ends = true stroke ends, then junction snapping (allow-list per layer pair) and overlap trimming.
5. `faces.py` - closed faces (white regions bounded by the skeleton): building outlines and attachments from face ids,
   regularized to the building axes (`bld2.py`), overlap-free (`bld3.py`).
6. `cent.py`, `diag.py` - objective QA: centre-of-stroke offset, overlaps, near-miss ends, uncovered ink.

Lesson: hand-reading coordinates from a downscaled render (even at 4x zoom) is not accurate enough; 20 of 65 features were
off the ink and 8 building polygons overlapped. Fit to the ink and measure.
