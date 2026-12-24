// #569: the grammar reads an instance whose first positional connection is a
// bit select as one of a user-defined primitive.
module cap #(parameter W = 1) (input logic d, c, input logic r = 0);
  logic z;
  always_ff @(posedge c) z <= d;
endmodule

primitive two (y, a, b);
  output y;
  input a, b;
  table
    1 1 : 1;
    0 ? : 0;
    ? 0 : 0;
  endtable
endprimitive

module top (input logic ca, cb, r, input logic [1:0] i, input logic [3:0] d);
  localparam K = 1;
  logic [3:0] q;
  logic a_q;
  logic [1:0] w;
  always_ff @(posedge ca) q <= d;
  always_ff @(posedge ca) a_q <= d[0];
  cap u (q[2], cb);
endmodule
