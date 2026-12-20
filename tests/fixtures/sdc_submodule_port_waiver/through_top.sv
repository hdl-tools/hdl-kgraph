// #294: get_ports x matches top.x and sub.x, but sub.x is bound to top.x:
// the crossing goes through the top-level port.
module sub(input logic clk_b, input logic x, output logic q);
  always_ff @(posedge clk_b) q <= x;
endmodule
module top(input logic clk_a, input logic clk_b, input logic d, output logic x,
           output logic q);
  always_ff @(posedge clk_a) x <= d;
  sub u_sub(.clk_b(clk_b), .x(x), .q(q));
endmodule
