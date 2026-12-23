// #447: x is driven only through u_child's `output reg q`, and read on clk_b.
module top (clk_a, clk_b, din, dout);
  input clk_a;
  input clk_b;
  input din;
  output reg dout;
  wire x;
  child u_child (.clk(clk_a), .d(din), .q(x));
  always @(posedge clk_b) dout <= x;
endmodule
