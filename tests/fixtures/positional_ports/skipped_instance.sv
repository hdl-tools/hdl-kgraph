// #487: an instance per branch, each with the ports of its branch.
module cap(
`ifdef SCAN
  input logic scan_en,
`endif
  input logic clk, input logic d, output logic q);
  always_ff @(posedge clk) q <= d;
endmodule
module top(input logic clk_a, input logic clk_b, input logic d, output logic q);
  logic a_q;
  logic scan;
  always_ff @(posedge clk_a) a_q <= d;
`ifdef SCAN
  cap u_scan(scan, clk_b, a_q, q);
`else
  cap u_cap(clk_b, a_q, q);
`endif
endmodule
