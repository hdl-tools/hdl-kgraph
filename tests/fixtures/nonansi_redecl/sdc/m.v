module m (clk, d, q);
  input clk;
  wire clk;
  input d;
  output q;
  reg q;
  always @(posedge clk) q <= d;
endmodule
