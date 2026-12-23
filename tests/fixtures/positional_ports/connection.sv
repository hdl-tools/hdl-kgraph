// #487: only the connection list has a conditional.
module cap(
  input logic clk, input logic d, output logic q);
  always_ff @(posedge clk) q <= d;
endmodule
module top(input logic clk_a, input logic clk_b, input logic d, output logic q);
  logic a_q;
  always_ff @(posedge clk_a) a_q <= d;
  cap u_cap(
`ifdef SIM
    clk_a,
`else
    clk_b,
`endif
    a_q, q);
endmodule
