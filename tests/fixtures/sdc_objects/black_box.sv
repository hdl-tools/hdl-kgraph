// #271: clocks on the output pins of a vendor primitive the corpus does not
// parse (a black box): `get_pins u_mmcm/CLKOUT0` names the net bound to it.
module btop(input logic clk_in, d, output logic q);
  logic clk_out0, clk_out1, dq;
  MMCME2_BASE u_mmcm(.CLKIN1(clk_in), .CLKOUT0(clk_out0), .CLKOUT1(clk_out1));
  always_ff @(posedge clk_out0) dq <= d;
  always_ff @(posedge clk_out1) q <= dq;
endmodule
