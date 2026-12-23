// #394: set_case_analysis on a net of the generate copy g.u beside the array
// u: each cleaf's crossing a_q -> q passes a mux whose select sel is tied.
module cleaf(input logic ca, cb, d, s, output logic q);
  logic a_q, sel, m;
  always_ff @(posedge ca) a_q <= d;
  always_ff @(posedge cb) sel <= s;
  assign m = sel ? a_q : 1'b0;
  always_ff @(posedge cb) q <= m;
endmodule
module top(input logic ca, cb, input logic [3:0] d, s, output logic [3:0] q);
  cleaf u [2:0] (.ca(ca), .cb(cb), .d(d[2:0]), .s(s[2:0]), .q(q[2:0]));
  if (1) begin : g
    cleaf u (.ca(ca), .cb(cb), .d(d[3]), .s(s[3]), .q(q[3]));
  end
endmodule
