// #487: a port of a skipped branch comes first; the instance is connected by position.
module cap(
`ifdef SCAN
  input logic scan_en,
`endif
  input logic clk, input logic d, output logic q);
  always_ff @(posedge clk) q <= d;
endmodule
module top(input logic clk_a, input logic clk_b, input logic d, output logic q);
  logic a_q;
  always_ff @(posedge clk_a) a_q <= d;
  cap u_cap(clk_b, a_q, q);
endmodule
