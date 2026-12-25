// `ifdef branches drive a clock net (#689), and connect another clock to one instance
// of a module whose crossing another instance always has (#687).
module leaf(input logic ca, cb, d, output logic q);
  logic r;
  always_ff @(posedge ca) r <= d;
  always_ff @(posedge cb) q <= r;
endmodule

module bufm(input logic i, output logic o);
  assign o = i;
endmodule

module top(input logic ca, cb, d, output logic q, p, z, y);
  logic a, b, k, j;
`ifdef X
  assign k = ca;
  bufm u_x (.i(ca), .o(j));
`else
  assign k = cb;
  assign j = cb;
`endif
  always_ff @(posedge k)  a <= d;
  always_ff @(posedge cb) z <= a;
  always_ff @(posedge j)  b <= d;
  always_ff @(posedge cb) y <= b;
  leaf u (.ca(ca), .cb(cb), .d(d), .q(q));
  leaf p_ (
`ifdef X
    .ca(ca),
`else
    .ca(cb),
`endif
    .cb(cb), .d(d), .q(p));
endmodule
