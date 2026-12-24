// #647: the first step of a path below mid is a generate block, a loop, an array,
// an escaped name or a black-box cell.
module leaf(input logic ca, cb, d, output logic q);
  logic r;
  always_ff @(posedge ca) r <= d;
  always_ff @(posedge cb) q <= r;
endmodule
module mid(input logic ca, cb, input logic [6:0] d, output logic [6:0] q);
  if (1) begin : g
    leaf u (.ca(ca), .cb(cb), .d(d[0]), .q(q[0]));
  end
  for (genvar i = 0; i < 2; i++) begin : lp
    leaf e (.ca(ca), .cb(cb), .d(d[1 + i]), .q(q[1 + i]));
  end
  leaf arr [1:0] (.ca(ca), .cb(cb), .d(d[4:3]), .q(q[4:3]));
  leaf \k-m (.ca(ca), .cb(cb), .d(d[5]), .q(q[5]));
  logic n;
  always_ff @(posedge ca) n <= d[6];
  always_ff @(posedge cb) q[6] <= n;
  vendor u_bb (.A(n));
endmodule
module top(input logic ca, cb, input logic [6:0] d, e, output logic [6:0] q1, q2);
  mid x (.ca(ca), .cb(cb), .d(d), .q(q1));
  mid y (.ca(ca), .cb(cb), .d(e), .q(q2));
endmodule
