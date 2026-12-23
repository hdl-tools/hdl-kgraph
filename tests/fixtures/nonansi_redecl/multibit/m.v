module m (clk_a, clk_b, d, q, y);
  input clk_a;
  input clk_b;
  input [7:0] d;
  output [7:0] q;
  reg [7:0] q;
  output [7:0] y;
  reg [7:0] s1, y;
  always @(posedge clk_a) q <= d;
  always @(posedge clk_b) begin s1 <= q; y <= s1; end
endmodule
