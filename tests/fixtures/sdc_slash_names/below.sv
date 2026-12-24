// The instance \m/u1 one level below the top, in a loop.
module leaf(input logic ca, cb, d, output logic q);
  logic a_q;
  always_ff @(posedge ca) a_q <= d;
  always_ff @(posedge cb) q <= a_q;
endmodule
module mid(input logic ca, cb, input logic [2:0] d, output logic [2:0] q);
  for (genvar i = 0; i <= 1; i++) begin : g
    leaf \m/u1 (.ca(ca), .cb(cb), .d(d[i]), .q(q[i]));
  end
  leaf \m/u2 (.ca(ca), .cb(cb), .d(d[2]), .q(q[2]));
endmodule
module top(input logic ca, cb, input logic [2:0] d, output logic [2:0] q);
  mid s (.ca(ca), .cb(cb), .d(d), .q(q));
endmodule
