// #402: a create_clock on dleaf.div promotes the CLOCKED_BY edge only when
// every copy of dleaf in the elaboration is constrained by it.
module dleaf(input logic ca, cb, pre, d, output logic q);
  logic div, a_q;
  always_ff @(posedge ca) div <= ~div;
  always @(posedge div or posedge pre) a_q <= d;
  always_ff @(posedge cb) q <= a_q;
endmodule
module top(input logic ca, cb, pre, input logic [3:0] d, output logic [3:0] q);
  dleaf v (.ca(ca), .cb(cb), .pre(pre), .d(d[0]), .q(q[0]));
  if (1) begin : g
    dleaf u (.ca(ca), .cb(cb), .pre(pre), .d(d[1]), .q(q[1]));
  end
endmodule
