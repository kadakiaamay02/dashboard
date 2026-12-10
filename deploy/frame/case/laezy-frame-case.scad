// Laezy Dashboard wall frame: a picture-frame case for the Waveshare 10.1DP-CAPLCD
// (10.1" 1280x800 HDMI touch screen) with a Raspberry Pi 4 mounted on the screen's back.
//
// Parts (set PART below, or use the ready STLs):
//   frame          the front: a frame border, the window, and walls to the back cover
//   back           the back cover: vents and two keyholes for hanging (stick 4 rubber feet on its
//                  corners so the vents have an air gap against the wall)
//   button         turn buttons that hold the screen in (print 4)
//   frame_left / frame_right / back_left / back_right / splice_frame / splice_back
//                  the same frame and cover in halves, for print beds under 290 mm
//   assembly       everything in place, for looking at
//
// Units: mm. Axes: x across, y up, z from the front face (0) towards the wall.

PART = "assembly";

/* ---------------------------------------------------------------- the screen */
glass_w = 239;      // touch glass, from Waveshare's spec
glass_h = 147;
glass_t = 2.0;
clr     = 0.4;      // gap around the glass on every side

// From the glass's front to the highest point on the back once the Pi is fitted
// (usually the Pi's USB ports). MEASURE THIS and change it before printing.
stack   = 45;

/* ---------------------------------------------------------------- the frame */
border  = 24;       // frame width around the glass
face_t  = 3;        // front plate
lip_lr  = 3.5;      // how far the front plate covers the glass's left and right edges
lip_tb  = 2.5;      // ... and its top and bottom edges
wall    = 3;
back_t  = 3;
room    = 3;        // space between the highest point and the back cover
depth_in = stack + room;          // inside depth, front plate to back cover
rc      = 3;        // outer corner radius
ch      = 1.5;      // chamfer on the front outer edge
wc      = 1.5;      // chamfer around the window
rim     = 2;        // ridge around the glass that keeps it centred

PW = glass_w + 2*clr;             // pocket for the glass
PH = glass_h + 2*clr;
W  = PW + 2*border;               // outside
H  = PH + 2*border;
D  = face_t + depth_in + back_t;  // front face to the back of the cover
OW = glass_w - 2*lip_lr;          // the window
OH = glass_h - 2*lip_tb;
glass_back = face_t + glass_t;    // z of the glass's back
ledge = glass_back + 0.4;         // z of the rim top and turn-button seats

CW = W - 2*wall - 0.6;            // back cover
CH = H - 2*wall - 0.6;

boss_d   = 9;
boss_in  = wall + 3.5;            // boss centre inset from the outside edge
insert_d = 4.0;                   // M3 heat-set insert (M3 x 5.7); use 2.6 for screws straight into plastic
insert_h = 6;
boss_pos = [ for (sx=[-1,1], sy=[-1,1]) [sx*(W/2-boss_in), sy*(H/2-boss_in)],
             for (sx=[-1,1], sy=[-1,1]) [sx*25, sy*(H/2-boss_in)] ];

tb_off = 5.5;                     // turn-button pivot, outside the pocket edge
tb_pos = [ for (sx=[-1,1], y=[-40,40]) [sx*(PW/2+tb_off), y] ];

vent_x  = [-100, -80, -60, -40, 40, 60, 80, 100];
notch_x = 118;                    // where the power cable leaves, bottom edge
key_y   = CH/2 - 19;              // keyholes, near the top
key_x   = 70;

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
            translate([0, 0, face_t]) linear_extrude(ledge-face_t)
                difference() { square([PW+2*rim, PH+2*rim], center=true); square([PW, PH], center=true); }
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
        for (x = vent_x, sy = [-1, 1])
            translate([x, sy*(H/2-wall/2), D-14]) cube([12, wall+2, 3.2], center=true);
        // where the power cable leaves (bottom, at the back edge)
        translate([notch_x, -H/2+wall/2, D-5]) cube([13, wall+2, 10.01], center=true);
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
        for (x = [-106:12:106], sy = [-1, 1])
            if (abs(x) > 34 && !(sy > 0 && abs(abs(x)-key_x) < 12))
                translate([x, sy*(CH/2-18), z0+back_t/2]) cube([3.2, 26, back_t+2], center=true);
    }
}

/* ---------------------------------------------------------------- turn button (print flat, bump up) */
module button() {
    difference() {
        union() {
            linear_extrude(2.5) hull() { circle(d=10); translate([6, 0]) circle(d=8); }
            translate([8, 0, 2.5]) cylinder(d=3, h=0.6);          // presses the glass a little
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
        square([228.6, 143], center=true);
    color("#2e7d4f") translate([20, 10, face_t+stack-23]) cube([85, 56, 23], center=false);
}

module placed_buttons() {
    for (p = tb_pos) translate([p[0], p[1], ledge])
        rotate([0, 0, p[0] > 0 ? 180 : 0]) mirror([0, 0, 1]) translate([0, 0, -2.5]) button();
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
