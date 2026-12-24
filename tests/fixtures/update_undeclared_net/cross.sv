// `leaf` synchronizes `a_q`; the edit that takes the synchronizer out also takes
// the port that is connected to the undeclared `n`.
module top(input logic clk_a, input logic clk_b, input logic d, output logic q);
  logic a_q;
  always_ff @(posedge clk_a) a_q <= d;
  leaf u(.clk(clk_b), .d(a_q), .en(n), .q(q));
endmodule
