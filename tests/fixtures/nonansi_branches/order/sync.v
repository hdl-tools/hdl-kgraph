// #444: the branches list the ports in another order and give `q` another
// direction. No macro is defined.
module sync(
`ifdef FPGA
  clk_b, clk_a, q, d,
`else
  clk_a, clk_b, d, q,
`endif
  en);
  input clk_a, clk_b, d, en;
`ifndef FPGA
  output q; reg q;
`else
  input q; wire q;
`endif
  reg a_q;
  always @(posedge clk_a) if (en) a_q <= d;
  always @(posedge clk_b) q <= a_q;
endmodule
