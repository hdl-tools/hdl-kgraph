// #475: the register s in u1 and u2, the array s_reg in u2 only.
module leaf(input logic ca, cb, d, output logic q);
  always_ff @(posedge cb) q <= d;
endmodule
module withreg(input logic ca, cb, input logic [1:0] d, output logic [1:0] q);
  logic [1:0] b_q, s;
  always_ff @(posedge ca) b_q <= d;
  always_ff @(posedge cb) s <= b_q;
  assign q = s;
endmodule
module witharr(input logic ca, cb, input logic [1:0] d, output logic [1:0] q, r);
  logic [1:0] a_q, s;
  always_ff @(posedge ca) a_q <= d;
  always_ff @(posedge cb) s <= a_q;
  assign r = s;
  leaf s_reg [1:0] (.ca(ca), .cb(cb), .d(a_q), .q(q));
endmodule
module top(input logic ca, cb, input logic [1:0] d, output logic [1:0] q, r, t);
  withreg u1 (.ca(ca), .cb(cb), .d(d), .q(t));
  witharr u2 (.ca(ca), .cb(cb), .d(d), .q(q), .r(r));
endmodule
