// SDC clocks on cells (#411): a register in a sub-module, one in a generate
// block, and an instance.
module cleaf(input logic ca, cb, d, output logic q, r);
  logic div, a_q, s1;
  always_ff @(posedge ca) div <= ~div;
  always_ff @(posedge div) a_q <= d;
  always_ff @(posedge cb) begin s1 <= a_q; q <= s1; end
  if (1) begin : gg
    logic gdiv, b_q, s1;
    always_ff @(posedge ca) gdiv <= ~gdiv;
    always_ff @(posedge gdiv) b_q <= d;
    always_ff @(posedge cb) begin s1 <= b_q; r <= s1; end
  end
endmodule
module ctop(input logic ca, cb, input logic [1:0] d, output logic [1:0] q, r);
  cleaf p1 (.ca(ca), .cb(cb), .d(d[0]), .q(q[0]), .r(r[0]));
  cleaf p2 (.ca(ca), .cb(cb), .d(d[1]), .q(q[1]), .r(r[1]));
endmodule
