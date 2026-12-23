// The directives are in the texts of macros.
`define SETUP \
  `ifdef FAST \
    `define NO_BODY \
  `endif
`define UNLESS(name) `ifndef name
`SETUP
module macro_text(input logic clk_a, input logic clk_b, input logic d, output logic q);
  logic a_q;
  always_ff @(posedge clk_a) a_q <= d;
`UNLESS(NO_BODY)
  always_ff @(posedge clk_b) q <= a_q;
`endif
endmodule
