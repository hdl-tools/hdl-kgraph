module top(input logic tck, input logic trst, input logic clk_a, input logic d, output logic q, output logic q2);
  logic a_q, t_q;
  always_ff @(posedge clk_a) a_q <= d;
  always @(posedge tck or posedge trst) t_q <= a_q;
  assign q = t_q;
  assign q2 = a_q;
endmodule
module tb;
  logic tck, trst, clk_a, d, q, q2;
  top u_top(.*);
endmodule
