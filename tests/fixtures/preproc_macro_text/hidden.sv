// #511: a_q crosses clk_a -> clk_b. A skipped `ifdef branch gives the macro that
// names the capture clock another text; a compile without defines does not see it.

`define CLK_1 clk_b
`ifdef FPGA
`undef CLK_1
`define CLK_1 clk_a
`endif
module undefined_and_redefined (
    input logic clk_a, input logic clk_b, input logic d, output logic q
);
  logic a_q;
  always_ff @(posedge clk_a) a_q <= d;
  always_ff @(posedge `CLK_1) q <= a_q;
endmodule

`define CLK_2 clk_b
`ifdef FPGA
`define CLK_2 clk_a
`endif
module redefined (
    input logic clk_a, input logic clk_b, input logic d, output logic q
);
  logic a_q;
  always_ff @(posedge clk_a) a_q <= d;
  always_ff @(posedge `CLK_2) q <= a_q;
endmodule

// The use had no text at all.
`define CLK_3 clk_b
`ifdef FPGA
`undef CLK_3
`endif
module undefined (
    input logic clk_a, input logic clk_b, input logic d, output logic q
);
  logic a_q;
  always_ff @(posedge clk_a) a_q <= d;
  always_ff @(posedge `CLK_3) q <= a_q;
endmodule

`ifndef FPGA
`define CLK_4 clk_b
`else
`define CLK_4 clk_a
`endif
module default_first (
    input logic clk_a, input logic clk_b, input logic d, output logic q
);
  logic a_q;
  always_ff @(posedge clk_a) a_q <= d;
  always_ff @(posedge `CLK_4) q <= a_q;
endmodule

`define CLK_5(x) x``_b
`ifdef FPGA
`define CLK_5(x) x``_a
`endif
module with_arguments (
    input logic clk_a, input logic clk_b, input logic d, output logic q
);
  logic a_q;
  always_ff @(posedge clk_a) a_q <= d;
  always_ff @(posedge `CLK_5(clk)) q <= a_q;
endmodule

`define SEL_6 clk_b
`define CLK_6 `SEL_6
`ifdef FPGA
`define SEL_6 clk_a
`endif
module through_another (
    input logic clk_a, input logic clk_b, input logic d, output logic q
);
  logic a_q;
  always_ff @(posedge clk_a) a_q <= d;
  always_ff @(posedge `CLK_6) q <= a_q;
endmodule

`define CLK_7 clk_b
`ifdef FPGA
`ifdef XILINX
`define CLK_7 clk_a
`endif
`endif
module deep_branch (
    input logic clk_a, input logic clk_b, input logic d, output logic q
);
  logic a_q;
  always_ff @(posedge clk_a) a_q <= d;
  always_ff @(posedge `CLK_7) q <= a_q;
endmodule

// Two bits through two flops: not synchronized. The skipped text is one bit.
`define RANGE_8 [1:0]
`ifdef FPGA
`define RANGE_8
`endif
module width (
    input logic clk_a, input logic clk_b, input logic [1:0] d, output logic [1:0] q
);
  logic `RANGE_8 a_q, s;
  always_ff @(posedge clk_a) a_q <= d;
  always_ff @(posedge clk_b) begin
    s <= a_q;
    q <= s;
  end
endmodule
