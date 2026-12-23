// #487: each branch has ports of its own, the skipped one more of them. `u_cap` has
// the connections of the selected branch, `u_both` those of both.
module cap(
`ifdef SCAN
  input logic scan_en, input logic scan_in,
`else
  input logic tie,
`endif
  input logic clk, input logic d, output logic q);
  always_ff @(posedge clk) q <= d;
endmodule
module top(input logic clk_a, input logic clk_b, input logic d, output logic q);
  logic a_q;
  logic s_en, s_in, q2;
  always_ff @(posedge clk_a) a_q <= d;
  cap u_cap(1'b0, clk_b, a_q, q);
  cap u_both(
`ifdef SCAN
    s_en, s_in,
`else
    1'b0,
`endif
    clk_b, a_q, q2);
endmodule
