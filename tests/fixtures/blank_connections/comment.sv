// #508: A comment in place of the blank.
module cap(input logic en, input logic clk, input logic d, output logic q);
  always_ff @(posedge clk) q <= d;
endmodule
module top(input logic clk_a, input logic clk_b, input logic d, output logic q);
  logic a_q;
  always_ff @(posedge clk_a) a_q <= d;
  cap u_cap(/* en */ , clk_b, // the clock
    a_q, q);
endmodule
