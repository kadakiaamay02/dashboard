# Wall frame case: printing and putting it together

A picture-frame case for the Waveshare 10.1DP-CAPLCD with a Raspberry Pi 4 fixed to its back.
Outside: 288 × 196 mm, 54 mm deep. Window: 232 × 142 mm, which shows the whole picture.

## Before you print: measure one thing

The case's depth is made for **45 mm** from the front of the glass to the highest point on the back
(usually the Pi's USB ports), once the Pi is fixed to the screen. Measure yours. If it's more than
45 mm, or a lot less, open `laezy-frame-case.scad` in OpenSCAD, change `stack = 45;`, and export again
(set `PART` to the part's name, then Render and Export as STL). Everything else follows from it.

## Which files

| Your print bed | Print |
| --- | --- |
| 290 × 200 mm or bigger | `frame.stl`, `back.stl` |
| Smaller (down to 145 × 200 mm) | `frame_left.stl`, `frame_right.stl`, `back_left.stl`, `back_right.stl`, `splice_frame.stl` ×2, `splice_back.stl` |
| Either way | `button.stl` ×4 |

The STLs are already the right way up: the frame on its front face, the back cover on its outside face,
the buttons with the small bump facing up. None needs supports.

## Settings

- PETG is best: the Pi warms the inside, and PLA can soften over months near 50 °C. PLA is fine in a cool room.
- 0.2 mm layers, 4 walls, 15–20 % infill, a brim on the frame (it's long and flat).
- Matte black filament looks most like a real frame.
- About 400 g of filament in all, and 12–16 hours of printing.

## Putting it together

1. **Inserts:** press an M3 heat-set insert into the top of each of the 8 posts with a soldering iron.
2. **Split version only:** glue the halves edge to edge (superglue or 2-part epoxy) on a flat table, then
   glue a `splice_frame` across the joint on the inside of the top and bottom borders, and `splice_back`
   across the middle of the back cover's inside.
3. **Screen:** lay the frame face down on a towel. Put the screen in, glass first; the ridge centres it.
4. **Buttons:** screw the 4 turn buttons onto their posts beside the glass with M3 × 6 screws, then turn
   each one over the glass edge. The small bump presses the glass gently. Don't overtighten.
5. **Cables:** plug in the Pi's power cable and lead it out through the notch in the bottom edge.
6. **Back:** screw the cover on with 8 countersunk M3 × 8 screws. Stick a rubber foot near each corner
   of the cover so the vents have an air gap against the wall.
7. **Hang it:** two screws in the wall, **140 mm apart** and level, heads sticking out about 6 mm.
   Fit the heads into the big holes of the keyholes and let the frame drop. Its top edge ends up about
   13 mm above the screws.

## If something doesn't fit

- **The glass is tight in the ridge:** sand the ridge, or raise `clr` (0.4 mm) and print again.
- **The buttons can't turn over the glass:** the screen's own back is in the way there. Turn them only
  part way; two buttons that reach are enough.
- **The window covers part of the picture:** lower `lip_lr` or `lip_tb`.
- **The cover won't close:** raise `stack` by the difference.
