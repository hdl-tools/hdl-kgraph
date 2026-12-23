// #447: a crossing launched by the flop behind an `output reg` port.
module t (clk_a, clk_b, din, dout, y);
  input clk_a;
  input clk_b;
  input din;
  output reg dout;
  output reg y;
  always @(posedge clk_a) dout <= din;
  always @(posedge clk_b) y <= dout;
endmodule
