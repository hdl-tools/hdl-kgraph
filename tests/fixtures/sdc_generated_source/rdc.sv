// #413: a reset launched on div clears a flop on cg, in top's u and in g's.
module rleaf(input logic ca, cg, d, output logic q);
  logic div, rst_q;
  always_ff @(posedge ca) div <= ~div;
  always_ff @(posedge div) rst_q <= d;
  always_ff @(posedge cg or negedge rst_q)
    if (!rst_q) q <= 1'b0;
    else q <= ~q;
endmodule
module top(input logic ca, cg1, cg2, input logic [1:0] d, output logic [1:0] q);
  rleaf u (.ca(ca), .cg(cg1), .d(d[0]), .q(q[0]));
  if (1) begin : g
    rleaf u (.ca(ca), .cg(cg2), .d(d[1]), .q(q[1]));
  end
endmodule
