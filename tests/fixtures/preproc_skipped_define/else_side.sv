`ifdef FAST
`define NO_BODY
`endif
module else_side(input logic clk_a, input logic clk_b, input logic d, output logic q);
  logic a_q;
  always_ff @(posedge clk_a) a_q <= d;
`ifdef NO_BODY
`else
  always_ff @(posedge clk_b) q <= a_q;
`endif
endmodule
