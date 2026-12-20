// #296: btop's shape with a second edge on pre and no reset template, so the
// flop's clock evidence is the 0.4 two-edge heuristic an SDC create_clock
// upgrades (#223). Instantiated twice; its clock net is internal.
module ebtop(input logic clk_in, pre, d, output logic q);
  logic clk_out0;
  MMCME2_BASE u_mmcm(.CLKIN1(clk_in), .CLKOUT0(clk_out0));
  always @(posedge clk_out0 or posedge pre) q <= d;
endmodule

module et2(input logic ca, cb, pre, d, output logic [1:0] q);
  ebtop u0(.clk_in(ca), .pre(pre), .d(d), .q(q[0]));
  ebtop u1(.clk_in(cb), .pre(pre), .d(d), .q(q[1]));
endmodule
