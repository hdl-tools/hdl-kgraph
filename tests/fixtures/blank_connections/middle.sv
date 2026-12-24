// #508: en is left open by a blank between two connections: no parse error.
module cap(input logic clk, input logic en, input logic d, output logic q);
  always_ff @(posedge clk) q <= d;
endmodule
module top(input logic clk_a, input logic clk_b, input logic d, output logic q);
  logic a_q;
  always_ff @(posedge clk_a) a_q <= d;
  cap u_cap(clk_b, , a_q, q);
endmodule
