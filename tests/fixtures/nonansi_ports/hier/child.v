// #447: a Verilog-2001 `output reg` port of a sub-module.
module child (clk, d, q);
  input clk;
  input d;
  output reg q;
  always @(posedge clk) q <= d;
endmodule
