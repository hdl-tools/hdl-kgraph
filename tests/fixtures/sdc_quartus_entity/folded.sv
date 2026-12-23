// #478: a register or net folded into its instance's name (#373, #417) that is
// also Quartus's entity:instance name: u_s_reg and u_n are instances of the
// unit leaf, and the instance leaf holds u with the flops s and n.
module leaf(input logic ca, cb, d, output logic q);
  logic l_q;
  always_ff @(posedge ca) l_q <= d;
  always_ff @(posedge cb) q <= l_q;
endmodule
module c_leaf(input logic ca, cb, d, output logic q);
  logic l_q;
  always_ff @(posedge ca) l_q <= d;
  always_ff @(posedge cb) q <= l_q;
endmodule
module other(input logic ca, cb, d, output logic q);
  logic n, s;
  always_ff @(posedge ca) n <= d;
  always_ff @(posedge cb) s <= n;
  assign q = s;
endmodule
module hold(input logic ca, cb, d, output logic q);
  other u (.ca(ca), .cb(cb), .d(d), .q(q));
endmodule
module mid(input logic ca, cb, d, output logic [2:0] q);
  if (1) begin : g
    leaf u_s_reg (.ca(ca), .cb(cb), .d(d), .q(q[0]));
  end
  leaf u_n (.ca(ca), .cb(cb), .d(d), .q(q[1]));
  hold leaf (.ca(ca), .cb(cb), .d(d), .q(q[2]));
endmodule
module clean(input logic ca, cb, d, output logic q);
  hold leaf (.ca(ca), .cb(cb), .d(d), .q(q));
endmodule
module direct(input logic ca, cb, d, output logic q);
  other leaf (.ca(ca), .cb(cb), .d(d), .q(q));
endmodule
module top(input logic ca, cb, d, output logic [5:0] q);
  mid m (.ca(ca), .cb(cb), .d(d), .q(q[2:0]));
  clean k (.ca(ca), .cb(cb), .d(d), .q(q[3]));
  direct c (.ca(ca), .cb(cb), .d(d), .q(q[4]));
  c_leaf n (.ca(ca), .cb(cb), .d(d), .q(q[5]));
endmodule
