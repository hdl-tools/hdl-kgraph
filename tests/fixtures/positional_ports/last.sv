// #487: the port of the skipped branch comes last.
module cap(
  input logic clk, input logic d, output logic q
`ifdef SCAN
  , input logic scan_en
`endif
);
  always_ff @(posedge clk) q <= d;
endmodule
module top(input logic clk_a, input logic clk_b, input logic d, output logic q);
  logic a_q;
  always_ff @(posedge clk_a) a_q <= d;
  cap u_cap(clk_b, a_q, q);
endmodule
