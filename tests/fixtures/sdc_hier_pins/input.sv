// #391: x (ca) crosses into q_reg (cb) through the input pin u/d.
module leaf(input logic cb, d, output logic q);
  always_ff @(posedge cb) q <= d;
endmodule

module top(input logic ca, cb, d0, output logic q0);
  logic x;
  always_ff @(posedge ca) x <= d0;
  leaf u (.cb(cb), .d(x), .q(q0));
endmodule
