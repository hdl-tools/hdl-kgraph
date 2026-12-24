// #661 with #640: `ifdef branches connect other bits. Without defines `u_bit` and
// `u_pair` are on one clock; with MORE they are not. `u_swap` is the other way round.
module leaf(input logic c, d, output logic q);
  always_ff @(posedge c) q <= d;
endmodule

module other(input logic c, d, output logic q);
  always_ff @(posedge c) q <= d;
endmodule

module pair(input logic [1:0] k, input logic d, output logic q);
  logic m;
  always_ff @(posedge k[0]) m <= d;
  always_ff @(posedge k[1]) q <= m;
endmodule

module branch_bit(input logic [1:0] ck, input logic d, output logic q);
  logic a;
  always_ff @(posedge ck[0]) a <= d;
  leaf u_bit (
`ifdef MORE
    .c(ck[1]),
`else
    .c(ck[0]),
`endif
    .d(a), .q(q));
endmodule

module branch_swap(input logic [1:0] ck, input logic d, output logic q);
  logic s;
  always_ff @(posedge ck[0]) s <= d;
  other u_swap (
`ifdef MORE
    .c(ck[0]),
`else
    .c(ck[1]),
`endif
    .d(s), .q(q));
endmodule

module branch_pair(input logic ca, cb, d, output logic q);
  pair u_pair (
`ifdef MORE
    .k({cb, ca}),
`else
    .k({ca, ca}),
`endif
    .d(d), .q(q));
endmodule
