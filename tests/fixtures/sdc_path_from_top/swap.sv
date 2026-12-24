// #647 with #639 and #651: the `p` at the top level has the crossing only with X, the
// one in `y` in each compile; `bf` is on a reset (u1) and on data (u2), whose crossing
// into `w` it would hide, and stands further down, too.
module leaf (input logic ca, cb, d);
  logic r, s;
  always_ff @(posedge ca) r <= d;
  always_ff @(posedge cb) s <= r;
endmodule

module bf (input logic ca, cb, d, i, output logic o);
  leaf v (.ca(ca), .cb(cb), .d(d));
  assign o = i;
endmodule

module blk (input logic ca, cb, d);
  leaf p (.ca(ca), .cb(cb), .d(d));
  bf u1 (.ca(ca), .cb(cb), .d(d), .i(d), .o());
endmodule

module chip (input logic ca, cb, d);
  logic rst_q, a_q, e, m, w, rst_n, x, z;
  leaf p (
`ifdef X
    .ca(ca),
`else
    .ca(cb),
`endif
    .cb(cb), .d(d));
  blk y (.ca(ca), .cb(cb), .d(d));
  always_ff @(posedge ca) a_q <= d;
  always_ff @(posedge cb) e <= d;
  always_ff @(posedge cb) rst_q <= d;
  assign m = a_q & e;
  bf u1 (.ca(ca), .cb(cb), .d(d), .i(rst_q), .o(rst_n));
  bf u2 (.ca(ca), .cb(cb), .d(d), .i(m), .o(w));
  always_ff @(posedge cb or negedge rst_n) if (!rst_n) x <= 1'b0; else x <= d;
  always_ff @(posedge cb) z <= w;
endmodule
