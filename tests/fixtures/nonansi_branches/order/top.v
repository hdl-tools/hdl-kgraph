// Connected by position: the order a compile without defines selects.
module top(input clk_a, input clk_b, input clk_c, input d, output reg y);
  wire x;
  sync u_sync (clk_a, clk_b, d, x, 1'b1);
  always @(posedge clk_c) y <= x;
endmodule
