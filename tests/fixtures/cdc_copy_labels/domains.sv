// #420: each copy of dleaf has a clock of its own, div; ca differs.
module dleaf(input logic ca, cb, d, output logic q);
  logic div, a_q;
  always_ff @(posedge ca) div <= ~div;
  always_ff @(posedge div) a_q <= d;
  always_ff @(posedge cb) q <= a_q;
endmodule
module top(input logic c1, c2, c3, cb, input logic [2:0] d, output logic [2:0] q);
  if (1) begin : g1
    dleaf u (.ca(c1), .cb(cb), .d(d[0]), .q(q[0]));
  end
  if (1) begin : g2
    dleaf u (.ca(c2), .cb(cb), .d(d[1]), .q(q[1]));
  end
  dleaf u (.ca(c3), .cb(cb), .d(d[2]), .q(q[2]));
endmodule
