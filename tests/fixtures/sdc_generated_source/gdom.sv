// #413: the leaf of gen.sv as top's own u and as the u of generate block g.
module gleaf(input logic ca, cg, d, output logic q);
  logic div, a_q;
  always_ff @(posedge ca) div <= ~div;
  always_ff @(posedge div) a_q <= d;
  always_ff @(posedge cg) q <= a_q;
endmodule
module top(input logic ca, cg1, cg2, input logic [1:0] d, output logic [1:0] q);
  gleaf u (.ca(ca), .cg(cg1), .d(d[0]), .q(q[0]));
  if (1) begin : g
    gleaf u (.ca(ca), .cg(cg2), .d(d[1]), .q(q[1]));
  end
endmodule
