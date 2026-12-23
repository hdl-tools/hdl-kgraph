// #417: nets whose instance path is folded into their name: m_u_a_q is m/u/a_q.
module leaf(input logic ca, cb, d, output logic q);
  logic a_q;
  always_ff @(posedge ca) a_q <= d;
  always_ff @(posedge cb) q <= a_q;
endmodule
module mid(input logic ca, cb, input logic [1:0] d, output logic [1:0] q);
  leaf u (.ca(ca), .cb(cb), .d(d[0]), .q(q[0]));
  leaf v (.ca(ca), .cb(cb), .d(d[1]), .q(q[1]));
endmodule
module top(input logic ca, cb, input logic [1:0] d, output logic [1:0] q);
  mid m (.ca(ca), .cb(cb), .d(d), .q(q));
endmodule
