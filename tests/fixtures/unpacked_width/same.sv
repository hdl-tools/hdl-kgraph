// #509: what does not change. The width that counts is that of the net that
// crosses, and a memory read at a variable index is no copy.
module packed_range(
  input logic clk_a, input logic clk_b, input logic [7:0] d, output logic [7:0] y);
  logic [7:0] q, s;
  always_ff @(posedge clk_a) q <= d;
  always_ff @(posedge clk_b) begin s <= q; y <= s; end
endmodule
module packed_elements(
  input logic clk_a, input logic clk_b, input logic [7:0] d [0:3], output logic [7:0] y [0:3]);
  logic [7:0] q [0:3], s [0:3];
  always_ff @(posedge clk_a) q <= d;
  always_ff @(posedge clk_b) begin s <= q; y <= s; end
endmodule
module scalar(
  input logic clk_a, input logic clk_b, input logic d, output logic y);
  logic q, s;
  always_ff @(posedge clk_a) q <= d;
  always_ff @(posedge clk_b) begin s <= q; y <= s; end
endmodule
module one_element(
  input logic clk_a, input logic clk_b, input logic d [0:0], output logic y [0:0]);
  logic q [0:0], s [0:0];
  always_ff @(posedge clk_a) q <= d;
  always_ff @(posedge clk_b) begin s <= q; y <= s; end
endmodule
module one_sized(
  input logic clk_a, input logic clk_b, input logic d [1], output logic y [1]);
  logic q [1], s [1];
  always_ff @(posedge clk_a) q <= d;
  always_ff @(posedge clk_b) begin s <= q; y <= s; end
endmodule
module stage_array(
  input logic clk_a, input logic clk_b, input logic d, output logic y);
  logic q;
  logic s [1:0];
  always_ff @(posedge clk_a) q <= d;
  always_ff @(posedge clk_b) begin s[0] <= q; s[1] <= s[0]; end
  assign y = s[1];
endmodule
module memory(
  input logic clk_a, input logic clk_b, input logic d, input logic we,
  input logic [2:0] wa, input logic [2:0] ra, output logic y);
  logic q [0:7];
  logic s;
  always_ff @(posedge clk_a) if (we) q[wa] <= d;
  always_ff @(posedge clk_b) begin s <= q[ra]; y <= s; end
endmodule
module wide_memory(
  input logic clk_a, input logic clk_b, input logic [7:0] d, input logic we,
  input logic [2:0] wa, input logic [2:0] ra, output logic [7:0] y);
  logic [7:0] q [0:7];
  logic [7:0] s;
  always_ff @(posedge clk_a) if (we) q[wa] <= d;
  always_ff @(posedge clk_b) begin s <= q[ra]; y <= s; end
endmodule
