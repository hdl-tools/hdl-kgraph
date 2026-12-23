// #487: positional parameters. `u_port` meets a conditional parameter, `u_over` also
// has a conditional override; each array element takes 8 bits of `x`.
module leaf #(
`ifdef BIG
  parameter int EXTRA = 1,
`endif
  parameter int W = 1) (input logic [W-1:0] a);
endmodule
module plain #(parameter int W = 1, parameter int D = 2) (input logic [W-1:0] a);
endmodule
module top(input logic [15:0] x);
  leaf #(8) u_port [1:0] (x);
  plain #(
`ifdef BIG
    16,
`else
    8,
`endif
    4) u_over [1:0] (x);
endmodule
