// #401: set_case_analysis on u/sel beside the generate copy g.u: each
// cleaf's crossing a_q -> q passes a mux whose select sel is tied.
module cleaf(input logic ca, cb, d, s, output logic q);
  logic a_q, sel, m;
  always_ff @(posedge ca) a_q <= d;
  always_ff @(posedge cb) sel <= s;
  assign m = sel ? a_q : 1'b0;
  always_ff @(posedge cb) q <= m;
endmodule
module top(input logic ca, cb, input logic [1:0] d, s, output logic [1:0] q);
  cleaf u (.ca(ca), .cb(cb), .d(d[0]), .s(s[0]), .q(q[0]));
  if (1) begin : g
    cleaf u (.ca(ca), .cb(cb), .d(d[1]), .s(s[1]), .q(q[1]));
  end
endmodule
