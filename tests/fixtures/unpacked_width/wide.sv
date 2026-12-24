// #509: a register with an unpacked dimension crosses clk_a -> clk_b through two
// flops, bit by bit: unsafe, as with the packed range `[7:0]`.
module ansi_port(
  input logic clk_a, input logic clk_b, input logic d [7:0],
  output reg q [7:0], output logic y [7:0]);
  logic s [7:0];
  always_ff @(posedge clk_a) q <= d;
  always_ff @(posedge clk_b) begin s <= q; y <= s; end
endmodule
module internal(
  input logic clk_a, input logic clk_b, input logic d [7:0], output logic y [7:0]);
  logic q [7:0], s [7:0];
  always_ff @(posedge clk_a) q <= d;
  always_ff @(posedge clk_b) begin s <= q; y <= s; end
endmodule
module sized(
  input logic clk_a, input logic clk_b, input logic d [8], output logic y [8]);
  logic q [8], s [8];
  always_ff @(posedge clk_a) q <= d;
  always_ff @(posedge clk_b) begin s <= q; y <= s; end
endmodule
module parametric(
  input logic clk_a, input logic clk_b, input logic d [8], output logic y [8]);
  localparam N = 8;
  logic q [N], s [N];
  always_ff @(posedge clk_a) q <= d;
  always_ff @(posedge clk_b) begin s <= q; y <= s; end
endmodule
module two_dims(
  input logic clk_a, input logic clk_b, input logic d [0:0][1:0], output logic y [0:0][1:0]);
  logic q [0:0][1:0], s [0:0][1:0];
  always_ff @(posedge clk_a) q <= d;
  always_ff @(posedge clk_b) begin s <= q; y <= s; end
endmodule
module non_ansi(clk_a, clk_b, d, q, y);
  input clk_a, clk_b;
  input d [7:0];
  output q [7:0];
  output y [7:0];
  reg q [7:0];
  reg y [7:0];
  reg s [7:0];
  always_ff @(posedge clk_a) q <= d;
  always_ff @(posedge clk_b) begin s <= q; y <= s; end
endmodule
module per_element(
  input logic clk_a, input logic clk_b, input logic d [1:0], output logic y [1:0]);
  logic q [1:0], s [1:0];
  always_ff @(posedge clk_a) begin q[0] <= d[0]; q[1] <= d[1]; end
  always_ff @(posedge clk_b) begin
    s[0] <= q[0]; s[1] <= q[1];
    y[0] <= s[0]; y[1] <= s[1];
  end
endmodule
