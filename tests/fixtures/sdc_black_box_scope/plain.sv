// u_bb in top's own scope, no generate block.
module top(input logic ca, cb, d, output logic q, y);
  logic a, s;
  always_ff @(posedge ca) a <= d;
  always_ff @(posedge cb) s <= a;
  assign q = s;
  bbcell u_bb (.A(a), .Y(y));
endmodule
