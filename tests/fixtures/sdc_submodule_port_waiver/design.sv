// #294: get_ports x matches top.x and sub.x; only u_sub.x carries a crossing.
module sub(input logic clk_b, input logic x, output logic q);
  always_ff @(posedge clk_b) q <= x;
endmodule
module top(input logic clk_a, input logic clk_b, input logic x, input logic d,
           output logic q, output logic q2);
  logic a_q;
  always_ff @(posedge clk_a) a_q <= d;
  sub u_sub(.clk_b(clk_b), .x(a_q), .q(q));   // sub's x carries clk_a data
  always_ff @(posedge clk_b) q2 <= x;          // top's x: no crossing
endmodule
