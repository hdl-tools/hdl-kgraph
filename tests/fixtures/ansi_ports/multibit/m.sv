module m (input clk_a, input clk_b, input [7:0] d,
          output reg [7:0] y, q);
  reg [7:0] s;
  always @(posedge clk_a) q <= d;
  always @(posedge clk_b) begin s <= q; y <= s; end
endmodule
