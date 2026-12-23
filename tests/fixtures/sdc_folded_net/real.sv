// #417: a real net u_a_q beside the instance u, whose own a_q folds to that name.
module leaf(input logic ca, cb, d, output logic q);
  logic a_q;
  always_ff @(posedge ca) a_q <= d;
  always_ff @(posedge cb) q <= a_q;
endmodule
module top(input logic ca, cb, input logic [1:0] d, output logic [1:0] q);
  logic u_a_q;
  always_ff @(posedge ca) u_a_q <= d[1];
  always_ff @(posedge cb) q[1] <= u_a_q;
  leaf u (.ca(ca), .cb(cb), .d(d[0]), .q(q[0]));
endmodule
