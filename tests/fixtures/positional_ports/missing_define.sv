// #487: the instance connects more ports than a compile without defines has, so the
// design needs SCAN (and not DEBUG), which the build was not given.
module cap(
`ifdef SCAN
  input logic scan_en,
`endif
`ifdef DEBUG
  input logic dbg,
`endif
  input logic clk, input logic d, output logic q);
  always_ff @(posedge clk) q <= d;
endmodule
module top(input logic clk_a, input logic clk_b, input logic d, output logic q);
  logic a_q;
  logic scan;
  always_ff @(posedge clk_a) a_q <= d;
  cap u_cap(scan, clk_b, a_q, q);
endmodule
