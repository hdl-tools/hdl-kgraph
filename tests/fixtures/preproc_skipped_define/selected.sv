// Control: the branch that defines NO_BODY is the selected one.
`ifdef FAST
`else
`define NO_BODY
`endif
module selected(input logic clk_a, input logic clk_b, input logic d, output logic q);
  logic a_q;
  always_ff @(posedge clk_a) a_q <= d;
`ifndef NO_BODY
  always_ff @(posedge clk_b) q <= a_q;
`endif
endmodule
