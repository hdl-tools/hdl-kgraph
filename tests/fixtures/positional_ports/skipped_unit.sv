// #487: the whole module is in a skipped branch: its ports are alike.
`ifdef USE_CAP
module cap(
  input logic clk, input logic d, output logic q);
  always_ff @(posedge clk) q <= d;
endmodule
`endif
module top(input logic clk_a, input logic clk_b, input logic d, output logic q);
  logic a_q;
  always_ff @(posedge clk_a) a_q <= d;
  cap u_cap(clk_b, a_q, q);
endmodule
