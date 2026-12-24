// m has a register s and an instance array s_reg: m_s_reg[0] is the instance.
module leaf(input logic ca, cb, d, output logic q);
  logic a_q;
  always_ff @(posedge ca) a_q <= d;
  always_ff @(posedge cb) q <= a_q;
endmodule
module mid(input logic ca, cb, input logic [2:0] d, output logic [2:0] q);
  logic b_q;
  logic [3:0] s;
  leaf s_reg [1:0] (.ca(ca), .cb(cb), .d(d[1:0]), .q(q[1:0]));
  always_ff @(posedge ca) b_q <= d[2];
  always_ff @(posedge cb) s <= {4{b_q}};
  assign q[2] = s[0];
endmodule
module top(input logic ca, cb, input logic [2:0] d, output logic [2:0] q);
  mid m (.ca(ca), .cb(cb), .d(d), .q(q));
endmodule
