// #387: set_case_analysis on a Quartus-form net. Each cleaf's crossing
// a_q -> q passes a mux whose select sel is tied by the case analysis:
//   u[2:0]     an array (one element tied)
//   ub[64:0]   an array past the element cap (64): not split
//   p1, p2     two plain instances (p1:sel names p1 only)
module cleaf(input logic ca, cb, d, s, output logic q);
  logic a_q, sel, m;
  always_ff @(posedge ca) a_q <= d;
  always_ff @(posedge cb) sel <= s;
  assign m = sel ? a_q : 1'b0;
  always_ff @(posedge cb) q <= m;
endmodule
module bleaf(input logic ca, cb, d, s, output logic q);
  logic a_q, sel, m;
  always_ff @(posedge ca) a_q <= d;
  always_ff @(posedge cb) sel <= s;
  assign m = sel ? a_q : 1'b0;
  always_ff @(posedge cb) q <= m;
endmodule
module pleaf(input logic ca, cb, d, s, output logic q);
  logic a_q, sel, m;
  always_ff @(posedge ca) a_q <= d;
  always_ff @(posedge cb) sel <= s;
  assign m = sel ? a_q : 1'b0;
  always_ff @(posedge cb) q <= m;
endmodule
module top(input logic ca, cb, input logic [2:0] d, s, input logic [64:0] bd, bs,
           input logic [1:0] pd, ps, output logic [2:0] q, output logic [64:0] bq,
           output logic [1:0] pq);
  cleaf u [2:0] (.ca(ca), .cb(cb), .d(d), .s(s), .q(q));
  bleaf ub [64:0] (.ca(ca), .cb(cb), .d(bd), .s(bs), .q(bq));
  pleaf p1(.ca(ca), .cb(cb), .d(pd[0]), .s(ps[0]), .q(pq[0]));
  pleaf p2(.ca(ca), .cb(cb), .d(pd[1]), .s(ps[1]), .q(pq[1]));
endmodule
