// #661 with #639, #640, #647, #651 and #662: the clocks are the two bits of `k`.
// `arr` has an element on both bits and one on one of them, and is in `mid` and, one
// level higher, in `top`. `p` is at the top level and in `y`. `bf` is on a reset (u1)
// and on data (u2), whose crossing into `w` it would hide. `s` depends on X.
module leaf (input logic [1:0] k, input logic d);
  logic r, q;
  always_ff @(posedge k[0]) r <= d;
  always_ff @(posedge k[1]) q <= r;
endmodule

module arr (input logic [1:0] k, input logic d);
  for (genvar i = 0; i < 2; i++) begin : g
    leaf x (.k({k[1], k[i]}), .d(d));
  end
endmodule

module mid (input logic [1:0] k, input logic d);
  arr h (.k(k), .d(d));
endmodule

module blk (input logic [1:0] k, input logic d);
  mid p (.k(k), .d(d));
endmodule

module bf (input logic [1:0] k, input logic d, i, output logic o);
  leaf v (.k(k), .d(d));
  assign o = i;
endmodule

module take (input logic c, input logic d);
  logic t;
  always_ff @(posedge c) t <= d;
endmodule

module chip (input logic [1:0] k, input logic d);
  logic a_q, b_q, e, m, w, rst_q, rst_n, x, z;
  mid p (.k(k), .d(d));
  mid p2 (.k(k), .d(d));
  arr u (.k(k), .d(d));
  blk y (.k(k), .d(d));
  always_ff @(posedge k[0]) a_q <= d;
  always_ff @(posedge k[1]) b_q <= d;
  always_ff @(posedge k[1]) e <= d;
  always_ff @(posedge k[1]) rst_q <= d;
  assign m = a_q & e;
  bf u1 (.k({k[1], k[1]}), .d(d), .i(rst_q), .o(rst_n));
  bf u2 (.k({k[1], k[1]}), .d(d), .i(m), .o(w));
  always_ff @(posedge k[1] or negedge rst_n) if (!rst_n) x <= 1'b0; else x <= d;
  always_ff @(posedge k[1]) z <= w;
  take s (
`ifdef X
    .d(a_q),
`else
    .d(b_q),
`endif
    .c(k[1]));
endmodule
