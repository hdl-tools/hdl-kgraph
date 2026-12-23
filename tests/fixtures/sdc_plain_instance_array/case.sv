// #427: set_case_analysis on an instance array's sel: each cleaf's crossing
// a_q -> q passes a mux whose select sel is tied.
module cleaf(input logic ca, cb, d, s, output logic q);
  logic a_q, sel, m;
  always_ff @(posedge ca) a_q <= d;
  always_ff @(posedge cb) sel <= s;
  assign m = sel ? a_q : 1'b0;
  always_ff @(posedge cb) q <= m;
endmodule
module top(input logic ca, cb, input logic [1:0] d, s, output logic [1:0] q);
  cleaf u [1:0] (.ca(ca), .cb(cb), .d(d), .s(s), .q(q));
endmodule
