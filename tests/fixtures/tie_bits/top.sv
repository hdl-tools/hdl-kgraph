// A tie on bits of a vector (#693): `s` and `v` have other bits that are free.
module bf(input logic i, output logic o);
  assign o = i;
endmodule

module pick(input logic [3:0] sel, input logic a, e, output logic o);
  assign o = sel ? a : e;
endmodule

module top(input logic ca, cb, d, e, input logic [3:0] i, output logic [7:0] q);
  logic a_q, w0, w1, w2;
  logic [3:0] s;
  logic [1:0] v, x;
  always_ff @(posedge ca) a_q <= d;
  always_ff @(posedge ca) v <= i[1:0];
  always_ff @(posedge cb) s <= i;

  always_ff @(posedge cb) q[0] <= s ? a_q : e;
  always_ff @(posedge cb) if (!s) q[1] <= a_q; else q[1] <= e;
  always_ff @(posedge cb) case (s) 1'b0: q[2] <= a_q; default: q[2] <= e; endcase
  always_ff @(posedge cb) q[3] <= s == 1'b1 ? e : a_q;
  pick u_pick (.sel(s), .a(a_q), .e(e), .o(w2));
  always_ff @(posedge cb) q[4] <= w2;

  bf u0 (.i(v[0]), .o(w0));
  bf u1 (.i(v[1]), .o(w1));
  always_ff @(posedge cb) q[5] <= w0;
  always_ff @(posedge cb) q[6] <= w1;
  assign x[0] = v[0] & e;
  always_ff @(posedge cb) q[7] <= x[0];
endmodule
