// #496: `n` is not declared. The crossing on it is listed at 0.6.
module top(input logic clk_a, input logic clk_b, input logic d, output logic q);
  ff u_a(.clk(clk_a), .d(d), .q(n));
  ff u_b(.clk(clk_b), .d(n), .q(q));
endmodule
