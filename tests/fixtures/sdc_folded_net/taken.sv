// #417: names a real object keeps. The net s_a_q of mb and the net v_a_q of
// another module than the one the path m reaches; the instance u_a_q of mid;
// the black-box cell bb.
module leaf(input logic ca, cb, d, output logic q);
  logic a_q;
  always_ff @(posedge ca) a_q <= d;
  always_ff @(posedge cb) q <= a_q;
endmodule
module mid(input logic ca, cb, input logic [2:0] d, output logic [3:0] q);
  logic s_a_q;
  always_ff @(posedge ca) s_a_q <= d[0];
  always_ff @(posedge cb) q[3] <= s_a_q;
  leaf s (.ca(ca), .cb(cb), .d(d[0]), .q(q[0]));
  leaf u (.ca(ca), .cb(cb), .d(d[1]), .q(q[1]));
  leaf v (.ca(ca), .cb(cb), .d(d[2]), .q(q[2]));
  leaf u_a_q (.ca(ca), .cb(cb), .d(d[2]), .q());
endmodule
module other(input logic ca, cb, d, output logic q);
  logic v_a_q, t_a_q;
  always_ff @(posedge ca) begin v_a_q <= d; t_a_q <= d; end
  always_ff @(posedge cb) q <= v_a_q & t_a_q;
endmodule
module top(input logic ca, cb, input logic [3:0] d, output logic [6:0] q);
  mid m (.ca(ca), .cb(cb), .d(d[2:0]), .q(q[3:0]));
  other o (.ca(ca), .cb(cb), .d(d[3]), .q(q[4]));
  leaf t (.ca(ca), .cb(cb), .d(d[3]), .q(q[5]));
  vendor bb (.t_a_q(d[0]), .O(q[6]));
endmodule
