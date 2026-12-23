// #437: a real port d or q under an instance called like a register cell.
// one holds the instance s_reg, two the flop s and box the black box s_reg;
// x is launched on ca in each and captured on cb.
module leaf(input logic cb, d, output logic q);
  always_ff @(posedge cb) q <= d;
endmodule
module one(input logic ca, cb, d, output logic q);
  logic x;
  always_ff @(posedge ca) x <= d;
  leaf s_reg (.cb(cb), .d(x), .q(q));
endmodule
module two(input logic ca, cb, d, output logic q);
  logic x, s;
  always_ff @(posedge ca) x <= d;
  always_ff @(posedge cb) s <= x;
  assign q = s;
endmodule
module box(input logic ca, cb, d, output logic q, w);
  logic x;
  always_ff @(posedge ca) x <= d;
  always_ff @(posedge cb) q <= x;
  vendor_ff s_reg (.d(x), .q(w));
endmodule
module top(input logic ca, cb, input logic [2:0] d, output logic [2:0] q, output logic w);
  one u1 (.ca(ca), .cb(cb), .d(d[0]), .q(q[0]));
  two u2 (.ca(ca), .cb(cb), .d(d[1]), .q(q[1]));
  box v3 (.ca(ca), .cb(cb), .d(d[2]), .q(q[2]), .w(w));
endmodule
