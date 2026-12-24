// #647: a divided clock and a select in div, which only mid instantiates.
module div(input logic ck, cb, sel, d, output logic q);
  logic dv, s, a, r;
  always_ff @(posedge ck) dv <= ~dv;
  always_ff @(posedge ck) s <= sel;
  always_ff @(posedge dv) a <= d;
  always_ff @(posedge cb) r <= a & s;
  assign q = r;
endmodule
module mid(input logic ck, cb, sel, d, output logic q);
  div p (.ck(ck), .cb(cb), .sel(sel), .d(d), .q(q));
endmodule
module top(input logic ca, cb, sel, d, output logic q);
  mid x (.ck(ca), .cb(cb), .sel(sel), .d(d), .q(q));
endmodule
