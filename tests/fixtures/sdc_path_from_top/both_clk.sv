// #647: a divided clock and a select in the p of top and in the one of y.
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
module top(input logic ca, cb, sel, d, output logic [1:0] q);
  div p (.ck(ca), .cb(cb), .sel(sel), .d(d), .q(q[0]));
  mid y (.ck(ca), .cb(cb), .sel(sel), .d(d), .q(q[1]));
endmodule
