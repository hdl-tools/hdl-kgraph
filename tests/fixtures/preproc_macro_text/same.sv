// #511: read alike before. a_q crosses clk_a -> clk_b, but for the last two.

`ifdef FPGA
`define CLK_1 clk_a
`else
`define CLK_1 clk_b
`endif
module selected_last (
    input logic clk_a, input logic clk_b, input logic d, output logic q
);
  logic a_q;
  always_ff @(posedge clk_a) a_q <= d;
  always_ff @(posedge `CLK_1) q <= a_q;
endmodule

`define CLK_2 clk_b
module no_conditional (
    input logic clk_a, input logic clk_b, input logic d, output logic q
);
  logic a_q;
  always_ff @(posedge clk_a) a_q <= d;
  always_ff @(posedge `CLK_2) q <= a_q;
endmodule

`ifdef FPGA
`define CLK_3 clk_a
`endif
`define CLK_3 clk_b
module set_again (
    input logic clk_a, input logic clk_b, input logic d, output logic q
);
  logic a_q;
  always_ff @(posedge clk_a) a_q <= d;
  always_ff @(posedge `CLK_3) q <= a_q;
endmodule

// No other text to choose from: clk_a, so there is no crossing.
`ifdef FPGA
`define CLK_4 clk_a
`endif
module only_skipped (
    input logic clk_a, input logic clk_b, input logic d, output logic q
);
  logic a_q;
  always_ff @(posedge clk_a) a_q <= d;
  always_ff @(posedge `CLK_4) q <= a_q;
endmodule

// Inside the skipped branch its own text holds, so its flop is on clk_a.
`define CLK_5 clk_b
module inside_branch (
    input logic clk_a, input logic clk_b, input logic d, output logic q
);
  logic a_q;
  always_ff @(posedge clk_a) a_q <= d;
`ifdef FPGA
`define CLK_5 clk_a
  always_ff @(posedge `CLK_5) q <= a_q;
`endif
endmodule
