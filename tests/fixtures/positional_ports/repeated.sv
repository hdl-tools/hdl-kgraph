// #487: both branches declare `clk` (one port, #408), in both lists.
module cap(
`ifdef SCAN
  input logic clk, input logic scan_clk,
`else
  input logic clk,
`endif
  input logic d, output logic q);
  always_ff @(posedge clk) q <= d;
endmodule
module top(input logic clk_a, input logic clk_b, input logic d, output logic q);
  logic a_q;
  logic s_clk;
  always_ff @(posedge clk_a) a_q <= d;
  cap u_cap(
`ifdef SCAN
    clk_b, s_clk,
`else
    clk_b,
`endif
    a_q, q);
endmodule
