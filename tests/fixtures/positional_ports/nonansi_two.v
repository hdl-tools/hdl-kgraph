// #487: ports of two conditionals, first and between the others, in a non-ANSI list.
module cap(
`ifdef SCAN
  scan_en,
`endif
  clk,
`ifdef DEBUG
  dbg,
`endif
  d, q);
`ifdef SCAN
  input scan_en;
`endif
`ifdef DEBUG
  input dbg;
`endif
  input clk, d;
  output reg q;
  always @(posedge clk) q <= d;
endmodule
module top(input clk_a, input clk_b, input d, output q);
  reg a_q;
  always @(posedge clk_a) a_q <= d;
  cap u_cap(clk_b, a_q, q);
endmodule
