// #281: as sub_port.sv, with sub instantiated twice on two clocks (analysed
// per instance, so get_ports x names neither copy).
module sub(input logic clk_b, input logic x, output logic q);
  always_ff @(posedge clk_b) q <= x;
endmodule
module top(input logic clk_a, input logic clk_b, input logic clk_c, input logic d,
           output logic q0, output logic q1);
  logic a_q;
  always_ff @(posedge clk_a) a_q <= d;
  sub u0(.clk_b(clk_b), .x(a_q), .q(q0));
  sub u1(.clk_b(clk_c), .x(a_q), .q(q1));
endmodule
