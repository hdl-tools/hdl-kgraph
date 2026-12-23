// #487: the same with a non-ANSI port list.
module cap(
`ifdef SCAN
  scan_en,
`endif
  clk, d, q);
`ifdef SCAN
  input scan_en;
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
