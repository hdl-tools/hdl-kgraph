// #487: the port of the skipped branch stands between the others.
module cap(
  input logic clk,
`ifdef SCAN
  input logic scan_en,
`endif
  input logic d, output logic q);
  always_ff @(posedge clk) q <= d;
endmodule
module top(input logic clk_a, input logic clk_b, input logic d, output logic q);
  logic a_q;
  always_ff @(posedge clk_a) a_q <= d;
  cap u_cap(clk_b, a_q, q);
endmodule
