// #365: blk is a configured top that is also instantiated by soc, so its input
// port d carries a clk_a -> clk_b crossing.
module blk(input logic clk_b, input logic d, output logic q);
  always_ff @(posedge clk_b) q <= d;
endmodule
module soc(input logic clk_a, input logic clk_b, input logic din, output logic q);
  logic a_q;
  always_ff @(posedge clk_a) a_q <= din;
  blk u_blk(.clk_b(clk_b), .d(a_q), .q(q));
endmodule
