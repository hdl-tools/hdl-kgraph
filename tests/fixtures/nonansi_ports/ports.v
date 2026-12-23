// #447: every non-ANSI body port declaration shape. tree-sitter puts the
// names of an `output` with a variable type under
// list_of_variable_port_identifiers, which used to leave direction empty.
module forms (a, b, c, d, e, f, g, h, i, j, k, l, n, s, u, q, r, w, v, sg, io, iv, p0, p1, z);
  input a;
  output b;
  output logic c;
  input logic [3:0] d;
  output reg e;
  inout wire f;
  output var logic g;
  output logic h, i;
  output reg [7:0] j;
  input wire k;
  output integer l;
  input bit n;
  output int s;
  output int unsigned u;
  output reg q = 1'b0;
  output logic [1:0] r [0:3];
  output wire w;
  output [3:0] v;
  output signed [3:0] sg;
  inout logic io;
  input var logic iv;
  output reg p0 = 1'b0, p1 = 1'b1;
  output var z;
endmodule
