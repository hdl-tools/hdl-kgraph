// #413: div toggles on ca, a_q is launched on div and read on cg.
module gleaf(input logic ca, cg, d, output logic q);
  logic div, a_q;
  always_ff @(posedge ca) div <= ~div;
  always_ff @(posedge div) a_q <= d;
  always_ff @(posedge cg) q <= a_q;
endmodule
module top(input logic ca, cg1, cg2, input logic [1:0] d, output logic [1:0] q);
  gleaf p1 (.ca(ca), .cg(cg1), .d(d[0]), .q(q[0]));
  gleaf p2 (.ca(ca), .cg(cg2), .d(d[1]), .q(q[1]));
endmodule
