// Port lists whose later ports give no direction, no type, or neither
// (IEEE 1800-2017 23.2.2.3).
package types;
  typedef logic [3:0] nibble_t;
endpackage

interface bus_if;
  logic v;
  modport slave (input v);
endinterface

module continued #(parameter W = 8) (
  input clk, rst,
  input [7:0] a, b,
  input signed [3:0] c, d,
  input wire [W-1:0] e, f,
  input var logic [1:0] g,
  h,
  output reg signed [7:0] i, j, k,
  output byte l, m,
  output types::nibble_t n, o,
  output struct packed {logic x; logic y;} p, q
);
endmodule

module afresh (
  input [7:0] a, input b, c,
  output reg [7:0] d, [3:0] e, f,
  input logic [7:0] g, logic h, i,
  input wire [7:0] j, wire k, l,
  output logic [7:0] m, output n, o
);
endmodule

module unpacked (
  output reg a [7:0], b,
  input logic [3:0] c [0:1], d, e [0:2]
);
endmodule

module interfaces (
  input logic [7:0] a,
  bus_if.slave b, c,
  input d, e,
  bus_if f, g
);
endmodule

module expressions (
  input logic [7:0] a, .b(x), c,
  output .d(y), e
);
  logic [1:0] x, y;
endmodule

module directions (
  input logic [7:0] a, output b, c, inout [1:0] d, e
);
endmodule
