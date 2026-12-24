// One buffer module drives the asynchronous reset `rb` in one instance and
// data in another (#651): `a_q` crosses from ca to cb in `w`. The tests replace
// single lines.
module bf(input logic i, output logic o);
  assign o = i;
endmodule

module mid(input logic i, output logic o);
  bf b(.i(i), .o(o));
endmodule

module top(input logic ca, cb, d, e, f, output logic q, z);
  logic a_q, r_q, rb, x, w;
  always_ff @(posedge ca) a_q <= d;
  always_ff @(posedge cb) r_q <= d;
  assign x = a_q & e;
  bf u1(.i(r_q), .o(rb));
  bf u2(.i(x), .o(w));
  always_ff @(posedge cb or negedge rb) if (!rb) z <= 0; else z <= e;
  always_ff @(posedge cb) q <= w;
endmodule
