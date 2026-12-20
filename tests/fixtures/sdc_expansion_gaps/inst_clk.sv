// #279: a module that makes its own clocks (an MMCM black box), instantiated
// twice on different input clocks. Its clock nets are internal, so no port
// binding collapses and #180 alone analyses btop once for u0 and u1.
module btop(input logic clk_in, d, output logic q);
  logic clk_out0, clk_out1, dq;
  MMCME2_BASE u_mmcm(.CLKIN1(clk_in), .CLKOUT0(clk_out0), .CLKOUT1(clk_out1));
  always_ff @(posedge clk_out0) dq <= d;
  always_ff @(posedge clk_out1) q <= dq;
endmodule

module t2(input logic ca, cb, d, output logic [1:0] q);
  btop u0(.clk_in(ca), .d(d), .q(q[0]));
  btop u1(.clk_in(cb), .d(d), .q(q[1]));
endmodule
