// Only a skipped branch defines NO_BODY: a compile without defines reads the
// crossing.
`ifdef FAST
`define NO_BODY
`endif
module plain(input logic clk_a, input logic clk_b, input logic d, output logic q);
  logic a_q;
  always_ff @(posedge clk_a) a_q <= d;
`ifndef NO_BODY
  always_ff @(posedge clk_b) q <= a_q;
`endif
endmodule
