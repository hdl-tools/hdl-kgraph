// Names of set_case_analysis in braces and quotes (#481): a mux select per
// instance, in a generate block, and at the top level (a port and a net).
module kleaf(input logic ca, cb, d, s, scan_mode, output logic q, r);
  logic a_q, sel, m;
  always_ff @(posedge ca) a_q <= d;
  always_ff @(posedge cb) sel <= s;
  assign m = sel ? a_q : 1'b0;
  always_ff @(posedge cb) q <= m;
  if (1) begin : gg
    logic en, n;
    always_ff @(posedge cb) en <= s;
    assign n = en ? a_q : 1'b0;
    always_ff @(posedge cb) r <= n;
  end
endmodule
module ktop(
    input logic ca, cb, psel, input logic [1:0] d, s, output logic [1:0] q, r, output logic o, p
);
  logic t_q, isel, x, y;
  always_ff @(posedge ca) t_q <= d[0];
  always_ff @(posedge cb) isel <= s[0];
  assign x = psel ? t_q : 1'b0;
  assign y = isel ? t_q : 1'b0;
  always_ff @(posedge cb) begin o <= x; p <= y; end
  kleaf p1 (.ca(ca), .cb(cb), .d(d[0]), .s(s[0]), .scan_mode(s[0]), .q(q[0]), .r(r[0]));
  kleaf p2 (.ca(ca), .cb(cb), .d(d[1]), .s(s[1]), .scan_mode(s[1]), .q(q[1]), .r(r[1]));
endmodule
