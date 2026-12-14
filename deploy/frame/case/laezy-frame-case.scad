// Laezy Dashboard wall frame: a picture-frame case for a Waveshare HDMI touch screen with a
// Raspberry Pi 4 mounted on the screen's back.
//
// SCREEN picks the screen:
//   "9.3"   Waveshare 9.3inch 1600x600 LCD (part 9.3INC215600LCD). Outside 250 x 123 mm: the frame
//           prints in one piece on a 256 mm bed (Bambu Lab A1, P1S, X1).
//   "10.1"  Waveshare 10.1DP-CAPLCD, 1280x800. Outside 288 x 196 mm: one piece needs a 290 mm bed,
//           otherwise print the halves.
//
// Parts (set PART below, or use the ready STLs):
//   frame          the front: the border, the window, and walls to the back cover
//   back           the back cover: vents and two keyholes for hanging (stick 4 rubber feet on its
//                  corners so the vents have an air gap against the wall)
//   button         turn buttons that hold the screen in (print 4)
//   frame_left / frame_right / back_left / back_right / splice_frame / splice_back
//                  the 10.1" frame and cover in halves, for beds under 290 mm
//   assembly       everything in place, for looking at
//
// Units: mm. Axes: x across, y up, z from the front face (0) towards the wall.

SCREEN = "9.3";
PART = "assembly";

// From the glass's front to the highest point on the back once the Pi is fitted
// (usually the Pi's USB ports). MEASURE THIS and change it before printing.
stack   = 34;                     // measured on the 9.3" with the Pi fitted (was 45)

// 9.3" only: where the Pi's power plug sticks out past the glass. It leaves through a slot in the
// bottom wall (the frame hangs with that edge down; the setup's "flip" option turns the picture round).
// plug_from_tape: along the glass, from the end with the black tape on the screen's back to the
//                 middle of the plug. plug_z: from the glass's front to the middle of the plug.
// Leave plug_from_tape at 0 for no slot (then the cable leaves through the small notch).
plug_from_tape = 97.5;            // measured from a photo of the 9.3" with the Pi fitted
plug_z  = 19;                     // the Pi's USB-C sits about 19 mm above the glass's front
plug_w  = 20;                     // slot width: a USB-C plug's grip is about 12 mm wide, plus room for error

/* ---------------------------------------------------------------- each screen */
is93 = SCREEN == "9.3";
glass_w = 239;                    // touch glass, from Waveshare's specs (the same width for both)
glass_h = is93 ? 94 : 147;
glass_t = is93 ? 1.45 : 2.0;
module_w = is93 ? 231 : 228.6;    // the display module behind the glass
module_h = is93 ? 89 : 143;
border_lr = is93 ? 5.1 : 24;      // frame width left/right of the glass
border_tb = is93 ? 14 : 24;       // ... above and below it
lip_lr  = is93 ? 5 : 3.5;         // how far the front plate covers the glass's left and right edges
lip_tb  = 2.5;                    // ... and its top and bottom edges
clr     = 0.4;                    // gap around the glass on every side

/* ---------------------------------------------------------------- the frame */
face_t  = 3;        // front plate
wall    = 3;
back_t  = 3;
room    = 2;        // space between the highest point and the back cover
depth_in = stack + room;          // inside depth, front plate to back cover
rc      = 3;        // outer corner radius
ch      = 1.5;      // chamfer on the front outer edge
wc      = 1.5;      // chamfer around the window
rim     = 2;        // ridge around the glass that keeps it centred

PW = glass_w + 2*clr;             // pocket for the glass
PH = glass_h + 2*clr;
W  = PW + 2*border_lr;            // outside
H  = PH + 2*border_tb;
D  = face_t + depth_in + back_t;  // front face to the back of the cover
OW = glass_w - 2*lip_lr;          // the window
OH = glass_h - 2*lip_tb;
glass_back = face_t + glass_t;    // z of the glass's back
ledge = glass_back + 0.4;         // z of the rim top and turn-button seats

CW = W - 2*wall - 0.6;            // back cover
CH = H - 2*wall - 0.6;

boss_d   = is93 ? 8.5 : 9;
// The back cover's screws go into the posts. INSERTS = true: holes for M3 heat-set inserts
// (M3 x 5.7). false: the screws cut their own thread straight into the plastic (M3 x 10 countersunk,
// or #4 x 1/2" flat-head screws), with deeper holes for more grip.
INSERTS  = false;
insert_d = INSERTS ? 4.0 : 2.6;
insert_h = INSERTS ? 6 : 12;
// the plug's x: seen from the front with the plug edge at the bottom, the tape end is on the right,
// and +x runs to the left (the model is drawn looking from the wall's side)
has_slot = is93 && plug_from_tape > 0;
plug_x  = plug_from_tape - glass_w/2;
function clear_of_slot(x) = !has_slot || abs(x - plug_x) >= plug_w/2 + 8 ? x
    : (x > plug_x ? plug_x + plug_w/2 + 8 : plug_x - plug_w/2 - 8);
boss_pos = is93
    ? [ for (x=[-100, 0, 100], sy=[-1,1]) [sy < 0 ? clear_of_slot(x) : x, sy*(H/2-wall-4.0)] ]
    : [ for (sx=[-1,1], sy=[-1,1]) [sx*(W/2-wall-3.5), sy*(H/2-wall-3.5)],
        for (sx=[-1,1], sy=[-1,1]) [sx*25, sy*(H/2-wall-3.5)] ];

// turn buttons: [x, y, the way the tip points]. On the 9.3" they sit above and below the glass,
// where the glass reaches 2.5 mm past the display module; on the 10.1" beside it (5 mm past).
tb_pos = is93
    ? [ for (x=[-60, 60]) each [ [x, PH/2+5.0, -90], [x, -(PH/2+5.0), 90] ] ]
    : [ for (sx=[-1,1], y=[-40,40]) [sx*(PW/2+5.5), y, sx > 0 ? 180 : 0] ];
btn_tip   = is93 ? 4.9 : 6;       // centre of the tip's round end, from the pivot
btn_tip_d = is93 ? 5 : 8;
btn_d     = is93 ? 9 : 10;
bump_at   = is93 ? 6.4 : 8;
bump_d    = is93 ? 2 : 3;

vent_x  = is93 ? [-85, -65, -45, -25, 25, 45, 65, 85] : [-100, -80, -60, -40, 40, 60, 80, 100];
vent_ok = function (x, sy) !(has_slot && sy < 0 && abs(x - plug_x) < plug_w/2 + 9);
notch_x = is93 ? 112 : 118;       // where the power cable leaves, bottom edge
key_y   = is93 ? CH/2 - 18 : CH/2 - 19;    // keyholes, near the top
key_x   = is93 ? 85 : 70;          // (9.3": clear of the Pi's network port)
back_vent_x   = is93 ? [-102:12:102] : [-106:12:106];
back_vent_len = is93 ? 20 : 26;
back_vent_gap = is93 ? 0 : 34;   // keep the middle clear (the 10.1" splice goes there)

$fn = 48;

/* ---------------------------------------------------------------- helpers */
module rrect(w, h, r) { offset(r) square([w-2*r, h-2*r], center=true); }

/* ---------------------------------------------------------------- the frame */
module frame() {
    difference() {
        union() {
            difference() {
                hull() {
                    translate([0, 0, ch]) linear_extrude(D-ch) rrect(W, H, rc);
                    linear_extrude(ch) rrect(W-2*ch, H-2*ch, max(rc-ch, 0.5));
                }
                translate([0, 0, face_t]) linear_extrude(D) rrect(W-2*wall, H-2*wall, 1);
            }
            // ridge that keeps the glass centred
            // (on the 9.3" the border is narrow, so the ridge simply fills it out to the walls)
            translate([0, 0, face_t]) linear_extrude(ledge-face_t)
                difference() {
                    if (is93) rrect(W-wall, H-wall, 1); else square([PW+2*rim, PH+2*rim], center=true);
                    square([PW, PH], center=true);
                }
            // posts the back cover screws into
            for (p = boss_pos) translate([p[0], p[1], face_t]) cylinder(d=boss_d, h=depth_in);
            // seats for the turn buttons, level with the ridge
            for (p = tb_pos) translate([p[0], p[1], face_t]) cylinder(d=9, h=ledge-face_t);
        }
        // the window, chamfered on the front
        translate([0, 0, -1]) linear_extrude(face_t+2) square([OW, OH], center=true);
        hull() {
            translate([0, 0, -0.01]) linear_extrude(0.01) square([OW+2*wc, OH+2*wc], center=true);
            translate([0, 0, wc]) linear_extrude(0.01) square([OW, OH], center=true);
        }
        // inserts for the back cover
        for (p = boss_pos) translate([p[0], p[1], face_t+depth_in-insert_h]) cylinder(d=insert_d, h=insert_h+1);
        // pilot holes for the turn-button screws (blind: 0.8 mm left at the front)
        for (p = tb_pos) translate([p[0], p[1], 0.8]) cylinder(d=2.5, h=20);
        // vents in the top and bottom walls: air in at the bottom, out at the top
        for (x = vent_x, sy = [-1, 1]) if (vent_ok(x, sy))
            translate([x, sy*(H/2-wall/2), D-14]) cube([12, wall+2, 3.2], center=true);
        if (has_slot) {
            // the Pi's power plug passes through the bottom wall: a slot open to the back edge, round at the end
            z0 = face_t + plug_z - plug_w/2 + 1;
            translate([plug_x, -H/2+wall/2, 0]) {
                translate([0, 0, (z0 + D + 1)/2 + plug_w/4]) cube([plug_w, wall+2, D - z0 + 1 - plug_w/2], center=true);
                translate([0, 0, z0 + plug_w/2]) rotate([90, 0, 0]) cylinder(d=plug_w, h=wall+2, center=true);
            }
        } else {
            // where the power cable leaves (bottom, at the back edge)
            translate([notch_x, -H/2+wall/2, D-5]) cube([13, wall+2, 10.01], center=true);
        }
    }
}

/* ---------------------------------------------------------------- back cover (modelled in place) */
module keyhole_cut() {               // head goes in the big hole, then the frame drops onto the slot
    translate([0, 0, -1]) cylinder(d=9, h=back_t+2);
    translate([-2.25, 0, -1]) cube([4.5, 9, back_t+2]);
}
module keyhole_hood_outer() { translate([-8, -9, -5]) cube([16, 26, 5]); }      // room for the screw head to slide up
module keyhole_hood_inner() { translate([-5, -6, -3.6]) cube([10, 20, 3.61]); }

module back() {
    z0 = face_t + depth_in;          // inner face of the cover
    difference() {
        union() {
            translate([0, 0, z0]) linear_extrude(back_t) rrect(CW, CH, 1);
            for (sx = [-1, 1]) translate([sx*key_x, key_y, z0]) keyhole_hood_outer();
        }
        for (sx = [-1, 1]) translate([sx*key_x, key_y, z0]) { keyhole_cut(); keyhole_hood_inner(); }
        // countersunk M3 screws into the frame's posts
        for (p = boss_pos) translate([p[0], p[1], z0]) {
            translate([0, 0, -1]) cylinder(d=3.4, h=back_t+2);
            translate([0, 0, back_t-1.7]) cylinder(d1=3.4, d2=6.8, h=1.71);
        }
        // vents, two rows
        for (x = back_vent_x, sy = [-1, 1])
            if (abs(x) > back_vent_gap && !(sy > 0 && abs(abs(x)-key_x) < 12))
                translate([x, sy*(CH/2-18), z0+back_t/2]) cube([3.2, back_vent_len, back_t+2], center=true);
    }
}

/* ---------------------------------------------------------------- turn button (print flat, bump up) */
module button() {
    difference() {
        union() {
            linear_extrude(2.5) hull() { circle(d=btn_d); translate([btn_tip, 0]) circle(d=btn_tip_d); }
            translate([bump_at, 0, 2.5]) cylinder(d=bump_d, h=0.6);   // presses the glass a little
        }
        translate([0, 0, -1]) cylinder(d=3.4, h=5);
    }
}

/* ---------------------------------------------------------------- splices for the split versions */
module splice_frame() { linear_extrude(3) rrect(38, 14, 2); }
module splice_back()  { linear_extrude(3) rrect(60, 110, 3); }

module half(side) {                  // side -1 = left, 1 = right
    intersection() {
        children();
        translate([side > 0 ? 0 : -W, -H, -50]) cube([W, 2*H, 200]);
    }
}

/* ---------------------------------------------------------------- assembly view */
module glass_stand_in() {
    color("#101012") translate([0, 0, face_t]) linear_extrude(glass_t) square([glass_w, glass_h], center=true);
    color("#2a2b2e") translate([0, 0, glass_back]) linear_extrude(stack-glass_t-16)
        square([module_w, module_h], center=true);
    color("#2e7d4f") translate(is93 ? [10, -28, face_t+stack-23] : [20, 10, face_t+stack-23]) cube([85, 56, 23]);
}

module placed_buttons() {
    for (p = tb_pos) translate([p[0], p[1], ledge])
        rotate([0, 0, p[2]]) mirror([0, 0, 1]) translate([0, 0, -2.5]) button();
}

/* ---------------------------------------------------------------- output */
if (PART == "frame")        frame();
if (PART == "frame_left")   half(-1) frame();
if (PART == "frame_right")  half(1) frame();
if (PART == "back")         rotate([180, 0, 0]) translate([0, 0, -D]) back();
if (PART == "back_left")    rotate([180, 0, 0]) translate([0, 0, -D]) half(-1) back();
if (PART == "back_right")   rotate([180, 0, 0]) translate([0, 0, -D]) half(1) back();
if (PART == "button")       button();
if (PART == "splice_frame") splice_frame();
if (PART == "splice_back")  splice_back();
if (PART == "assembly") {
    color("#1c1d1f") frame();
    glass_stand_in();
    color("#c7884c") placed_buttons();
    color("#26272a") translate([0, 0, 40]) back();
}
