// N02 관제탑 R1 | Bambu Lab H2S | 단위 mm
// OpenSCAD에서 part를 선택한 뒤 F6으로 렌더링하고 STL로 내보내세요.
// plate는 6개를 베드 위에 놓습니다. assembly는 형상 확인용입니다.
// 개별 출력 시 post만 두 개 필요합니다. 나머지는 각 한 개씩 출력합니다.
// 먼저 fit_test로 끼워 맞춤을 확인하세요. 베드·보드·체결품은 출력하지 않습니다.
part = "plate"; // [plate,fit_test,assembly,base,guard,post,collar,camera_deck,test_socket,test_post]

// 소켓 한쪽의 여유량. 헐거우면 줄이고 빠듯하면 늘립니다.
fit = 0.35; // [0.15:0.05:0.65]
// 기둥 한 단 높이. 1 mm 바꾸면 웹캠 받침 높이는 2 mm 바뀝니다.
post_h = 131.5; // [125:0.5:150]
// 덮개를 받치는 다리의 길이. 변경 시 M3 볼트 길이도 확인하세요.
guard_h = 36; // [32:1:50]

/* [Hidden] */
$fn = $preview ? 32 : 80;
eps = 0.02;
bore_m4 = 4.6;
bore_m3 = 3.5;
bore_pi = 2.9;
anchor_z = 8;
post_y = 40;
deck_y = 23;
join_z = anchor_z + post_h;
top_z = anchor_z + 2*post_h;
steel = "#233B50";
ice = "#BCD0DA";
teal = "#206E85";
orange = "#F57938";

// XY 중심과 아래쪽 Z를 기준으로 한 모서리 둥근 직육면체.
// 위·아래 45도 모따기는 각 코너의 원뿔대까지 함께 생성합니다.
module rounded(w,d,h,r,top=0,bot=0) {
    assert(min(w,d)>2*r && r>max(top,bot) && h>top+bot);
    hull() for (x=[-1,1], y=[-1,1])
        translate([x*(w/2-r),y*(d/2-r),0]) {
            if (bot>0) cylinder(h=bot, r1=r-bot, r2=r);
            translate([0,0,bot]) cylinder(h=h-top-bot, r=r);
            if (top>0) translate([0,0,h-top]) cylinder(h=top, r1=r, r2=r-top);
        }
}

module oblong(length,width,h,angle=90) {
    rotate([0,0,angle]) hull()
        for (x=[-1,1]) translate([x*(length-width)/2,0,0]) cylinder(d=width,h=h);
}

module transverse(z) {
    for (x=[-16,16])
        translate([x,0,z]) rotate([90,0,0]) cylinder(h=44,d=bore_m4,center=true);
}

module socket(h,levels=[],bevel=1) {
    difference() {
        rounded(60,34,h,7,bevel,bevel);
        translate([0,0,-1]) rounded(48+2*fit,22+2*fit,h+2,4+fit);
        for (z=levels) transverse(z);
    }
}

module pi_positions() {
    for (x=[-39,19], y=[-45.5,3.5]) translate([x,y,0]) children();
}
module leg_positions() {
    for (x=[-50.5,50.5], y=[-34.5,34.5]) translate([x,y,0]) children();
}

// 실제 Pi 5가 앉는 일체형 지지대 4개와 아래쪽 나사 머리 홈.
module base() {
    difference() {
        union() {
            rounded(158,140,8,14,1.6,0.6);
            pi_positions() translate([0,0,8-eps]) cylinder(h=8+eps,d=5.8);
            translate([0,post_y,8]) socket(34,[16]);
        }
        pi_positions() {
            translate([0,0,-1]) cylinder(d=bore_pi,h=19);
            translate([0,0,-1]) cylinder(d=6.6,h=4);
        }
        translate([0,-21,0]) leg_positions() {
            translate([0,0,-1]) cylinder(d=bore_m3,h=12);
            translate([0,0,-1]) cylinder(d=7,h=4.5);
        }
        for (x=[-66,66], y=[-51,51]) translate([x,y,-1]) oblong(18,5.6,11);
        for (x=[-28,-19,-10,-1,8,29,37]) translate([x,-21,-1]) oblong(34,4.8,11);
        for (x=[-49,49], dx=[-5,5]) translate([x+dx,39,-1]) oblong(19,4.5,11);
    }
}

// 덮개와 카메라 받침은 출력할 때 평판을 아래에 둡니다.
module guard() {
    difference() {
        union() {
            rounded(114,82,4,7,0.8,0.6);
            leg_positions() translate([0,0,4-eps]) cylinder(d=10.5,h=guard_h+eps);
        }
        leg_positions() translate([0,0,-1]) cylinder(d=bore_m3,h=guard_h+6);
        for (i=[-5:5]) translate([8.5*i,0,-1]) oblong(52-1.15*i*i,4.8,6,-77);
    }
}

module post() {
    difference() {
        rounded(48,22,post_h,4,0.65,0.65);
        for (z=[16,post_h-16]) transverse(z);
        for (z=[post_h/2-16,post_h/2+16])
            translate([0,0,z]) rotate([90,0,0]) linear_extrude(height=30,center=true)
                polygon([[0,-13.5],[11,-2.5],[11,2.5],[0,13.5],[-11,2.5],[-11,-2.5]]);
    }
}
module collar() { socket(64,[16,48]); }
module camera_deck() {
    difference() {
        rounded(102,86,6,10,1.5,0.5);
        for (x=[-41,41], y=[9,-19]) translate([x,y,-1]) oblong(19,5,9);
    }
    translate([0,deck_y-post_y,6]) socket(34,[16]);
}

module test_socket() { socket(7,[],0); }
module test_post() {
    difference() {
        rounded(48,22,7,4,0.65,0.65);
        translate([0,0,-1]) rounded(40,14,10,2);
    }
}

module assembly() {
    color(steel) base();
    color(teal) translate([0,-21,anchor_z+guard_h+4]) rotate([180,0,0]) guard();
    color(ice) for (z=[anchor_z,join_z]) translate([0,post_y,z]) post();
    color(orange) translate([0,post_y,join_z-32]) collar();
    color(steel) translate([0,deck_y,top_z+6]) rotate([180,0,0]) camera_deck();
}

// H2S 베드의 왼쪽 앞 모서리를 (0,0)으로 둡니다. 층별 동시 출력용입니다.
module plate() {
    translate([104,108,0]) base();
    translate([260,79,0]) guard();
    translate([260,180,0]) camera_deck();
    for (x=[57,124]) translate([x,229,0]) post();
    translate([264,258,0]) collar();
}

if      (part=="plate") plate();
else if (part=="fit_test") {
    translate([134,160,0]) test_socket();
    translate([206,160,0]) test_post();
}
else if (part=="assembly") assembly();
else if (part=="base") base();
else if (part=="guard") guard();
else if (part=="post") post();
else if (part=="collar") collar();
else if (part=="camera_deck") camera_deck();
else if (part=="test_socket") test_socket();
else if (part=="test_post") test_post();
else assert(false,"part 선택값을 확인하세요.");
