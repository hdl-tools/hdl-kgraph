// #475: a register s wider than the instance array s_reg.
module leaf(input logic ca, cb, d, output logic q);
  always_ff @(posedge cb) q <= d;
endmodule
module top(input logic ca, cb, input logic [1:0] d, output logic [1:0] q, r);
  logic [1:0] a_q; logic [3:0] s;
  always_ff @(posedge ca) a_q <= d;
  always_ff @(posedge cb) s <= {a_q, a_q};
  assign r = s[1:0];
  leaf s_reg [1:0] (.ca(ca), .cb(cb), .d(a_q), .q(q));
endmodule
