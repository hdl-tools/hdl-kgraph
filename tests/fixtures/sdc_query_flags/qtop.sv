// #309: `a_q` is launched on clk_a and read on clk_b, unsynchronized (into
// u_sub) and through a 2-flop synchronizer (s1 -> q3).
module qsub(input logic clk_b, input logic x, output logic q);
  always_ff @(posedge clk_b) q <= x;
endmodule

module qtop(input logic clk_a, input logic clk_b, input logic x, input logic d,
            output logic q, output logic q2, output logic q3);
  logic a_q, s1;
  always_ff @(posedge clk_a) a_q <= d;
  qsub u_sub(.clk_b(clk_b), .x(a_q), .q(q));
  always_ff @(posedge clk_b) q2 <= x;
  always_ff @(posedge clk_b) begin s1 <= a_q; q3 <= s1; end
endmodule
