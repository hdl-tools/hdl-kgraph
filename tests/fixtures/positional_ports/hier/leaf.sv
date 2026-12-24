// #487: the module of an instance with a positional parameter in another file.
module leaf #(
`ifdef BIG
  parameter int EXTRA = 1,
`endif
  parameter int W = 1) (input logic [W-1:0] a);
endmodule
