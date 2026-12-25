// A glob of pins that matches ports of the instance and nets in it (#431):
// `s` is driven by the flop that captures `d`, `l` launches the crossing
// on `w`, past an inverter outside `u`, and `m` one into `n`.
module gleaf(input logic ca, cb, d, e, output logic q, o);
  logic s, l, m, n;
  always_ff @(posedge cb) s <= d;
  always_ff @(posedge ca) l <= e;
  always_ff @(posedge ca) m <= e;
  always_ff @(posedge cb) n <= m;
  assign q = 1'b0;
  assign o = ~l;
endmodule
module gtop(input logic ca, cb, d0, e0, output logic q0, z);
  logic x, y, w;
  always_ff @(posedge ca) x <= d0;
  gleaf u (.ca(ca), .cb(cb), .d(x), .e(e0), .q(q0), .o(y));
  assign w = ~y;
  always_ff @(posedge cb) z <= w;
endmodule
