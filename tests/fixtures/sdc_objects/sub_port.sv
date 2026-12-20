// #271: `get_ports clk_b` names no top-level port, only a port of psub.
module psub(input logic clk_a, clk_b, d, output logic q);
  logic src_q;
  always_ff @(posedge clk_a) src_q <= d;
  always_ff @(posedge clk_b) q <= src_q;
endmodule
module ptop(input logic ca, cb, d, output logic q);
  psub u0(.clk_a(ca), .clk_b(cb), .d(d), .q(q));
endmodule
