// #413: div toggles on ca, div2 on div; a_q is launched on div2, read on cb.
module hleaf(input logic ca, cb, d, output logic q);
  logic div, div2, a_q, s1;
  always_ff @(posedge ca) div <= ~div;
  always_ff @(posedge div) div2 <= ~div2;
  always_ff @(posedge div2) a_q <= d;
  always_ff @(posedge cb) begin
    s1 <= a_q;
    q <= s1;
  end
endmodule
module top(input logic ca, cb, input logic [1:0] d, output logic [1:0] q);
  hleaf p1 (.ca(ca), .cb(cb), .d(d[0]), .q(q[0]));
  hleaf p2 (.ca(ca), .cb(cb), .d(d[1]), .q(q[1]));
endmodule
