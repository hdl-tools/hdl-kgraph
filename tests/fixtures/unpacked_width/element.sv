// #509: one constant element, or one constant bit, crosses. Both count as the
// whole net: the safe side.
module unpacked_element(
  input logic clk_a, input logic clk_b, input logic [1:0] d, output logic y);
  logic q [2];
  logic w, s;
  always_ff @(posedge clk_a) begin q[0] <= d[0]; q[1] <= d[1]; end
  assign w = q[1];
  always_ff @(posedge clk_b) begin s <= w; y <= s; end
endmodule
module packed_bit(
  input logic clk_a, input logic clk_b, input logic [1:0] d, output logic y);
  logic [1:0] q;
  logic w, s;
  always_ff @(posedge clk_a) begin q[0] <= d[0]; q[1] <= d[1]; end
  assign w = q[1];
  always_ff @(posedge clk_b) begin s <= w; y <= s; end
endmodule
