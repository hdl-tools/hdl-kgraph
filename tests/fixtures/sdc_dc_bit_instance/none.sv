// #475: the vector register s alone.
module leaf(input logic ca, cb, d, output logic q);
  always_ff @(posedge cb) q <= d;
endmodule
module top(input logic ca, cb, input logic [1:0] d, output logic [1:0] q, r);
  logic [1:0] a_q, s;
  always_ff @(posedge ca) a_q <= d;
  always_ff @(posedge cb) s <= a_q;
  assign r = s;
endmodule
