# Wall frame case: printing and putting it together

A case for a Waveshare HDMI touch screen with a Raspberry Pi 4 fixed to its back.
There are two versions. `stl-9.3/` is the one for your screen and printer.

| | 9.3" (1600 × 600), `stl-9.3/` | 10.1" (1280 × 800), `stl-10.1/` |
| --- | --- | --- |
| Screen | Waveshare 9.3inch 1600x600 LCD (Micro Center SKU 967067) | Waveshare 10.1DP-CAPLCD |
| Outside | 250 × 123 × 42 mm | 288 × 196 × 54 mm |
| Prints in one piece on | a 256 mm bed: Bambu Lab A1, P1S, X1 | a 290 × 200 mm bed, or print the halves |
| Back-cover screws | 6 | 8 |
| Keyholes | 170 mm apart | 140 mm apart |

## Before you print: the depth

The 9.3" case is made for **34 mm** from the front of the glass to the highest point on the back (the
Pi's USB ports), measured with the Pi fitted on Waveshare's adapters. Its bottom edge has a slot that the
Pi's power plug passes through, 97.5 mm from the end of the glass with the black tape on the back. So it
hangs with the plug edge at the bottom; tick **It hangs upside down** in Settings when you make the frame
key, so the picture and touch turn round with it. The 10.1" case is made for 45 mm. If yours differs,
send the numbers and the parts can be re-exported, or open
`laezy-frame-case.scad` in OpenSCAD, change `stack = 45;` and export again
(`SCREEN` picks the screen, `PART` the part; set `INSERTS = true` if you'd rather use M3 heat-set
inserts).

## Printing on the Bambu Lab A1 (9.3" version)

**Plate 1:** `frame.stl`, plus `button.stl` four times. The frame lies on its front face with the long
side left to right; it fills 250 of the bed's 256 mm, so put it in the middle. The buttons go in the
space in front of or behind it.

**Plate 2:** `back.stl`, outside face down (as it comes).

Settings in Bambu Studio:
- Printer **Bambu Lab A1 0.4 nozzle**, process **0.20mm Standard @BBL A1**.
- Filament **PETG** (Bambu PETG HF or Basic) on the textured PEI plate. The Pi warms the inside,
  and PLA can soften over months near 50 °C. PLA is fine in a cool room.
- Wall loops **4**, sparse infill **15 % gyroid**, supports **off**: nothing needs them.
- No brim: there's no room for one beside the frame, and PETG holds well on textured PEI. If a
  corner lifts, use mouse ears no wider than 2 mm.
- Matte black looks most like a real frame.
- About 220 g of filament and roughly 8 hours in all.

## Hardware (9.3")

- 6 countersunk screws for the back cover: **M3 × 10**, or **#4 × 1/2" flat-head** screws from any
  hardware store. They cut their own thread into the plastic, so no inserts are needed.
- 4 × M3 × 6 button-head screws, for the turn buttons
- 4 stick-on rubber feet about 4 mm tall
- 2 wall screws with anchors: heads under 8.5 mm across, shanks under 4 mm

## Putting it together

1. **Threads:** before the screen goes in, drive each back-cover screw into its post once and back it
   out. That cuts the thread while it's easy to reach, and the cover goes on smoothly later. Don't
   overtighten screws in plastic; stop when the cover is snug.
2. **Screen:** lay the frame face down on a towel. Put the screen in, glass first; the ridge centres it.
3. **Buttons:** screw the 4 turn buttons onto their seats with M3 × 6 screws, then turn each one over
   the glass edge. On the 9.3" they sit above and below the glass and reach 2 mm over it; the small
   bump presses the glass gently. Don't overtighten.
4. **Cables:** plug the screen into the Pi's **HDMI 0** (next to the USB-C port). On the 9.3" the power
   plug sits in the slot in the bottom edge as the screen goes in, so plug the cable into the Pi first.
   On the 10.1", lead the cable out through the notch in the bottom edge.
5. **Back:** screw the cover on. Stick a rubber foot near each corner of the cover so the vents have an
   air gap against the wall.
6. **Hang it:** two screws in the wall, level and **170 mm apart** (140 mm for the 10.1"), heads
   sticking out about 6 mm. Fit the heads into the big holes of the keyholes and let the frame drop.
   Its top edge ends up about 12 mm above the screws.

## If something doesn't fit

- **The glass is tight in the ridge:** sand the ridge, or raise `clr` (0.4 mm) and print again.
- **A button can't turn over the glass:** the screen's own back is in the way there. Turn it only
  part way; three buttons that reach are enough.
- **The window covers part of the picture:** lower `lip_lr` or `lip_tb`.
- **The cover won't close:** raise `stack` by the difference.

## The 10.1" version on a smaller bed

Print `frame_left`, `frame_right`, `back_left` and `back_right`. Glue the halves edge to edge on a flat
table (superglue or 2-part epoxy), then glue a `splice_frame` across the joint on the inside of the top
and bottom borders, and `splice_back` across the middle of the back cover's inside.
