// #508: A blank at the end leaves the last port open.
module cap(input logic clk, input logic d, output logic q, output logic o);
  always_ff @(posedge clk) q <= d;
  assign o = d;
endmodule
module top(input logic clk_a, input logic clk_b, input logic d, output logic q);
  logic a_q;
  always_ff @(posedge clk_a) a_q <= d;
  cap u_cap(clk_b, a_q, q, );
endmodule
