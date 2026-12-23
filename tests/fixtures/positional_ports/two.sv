// #487: ports of two conditionals.
module cap(
`ifdef SCAN
  input logic scan_en,
`endif
  input logic clk,
`ifdef DEBUG
  input logic dbg,
`endif
  input logic d, output logic q);
  always_ff @(posedge clk) q <= d;
endmodule
module top(input logic clk_a, input logic clk_b, input logic d, output logic q);
  logic a_q;
  always_ff @(posedge clk_a) a_q <= d;
  cap u_cap(clk_b, a_q, q);
endmodule
