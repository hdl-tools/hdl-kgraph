// #508: The branch a compile without defines selects has the blank.
module cap(input logic en, input logic clk, input logic d, output logic q);
  always_ff @(posedge clk) q <= d;
endmodule
module top(input logic clk_a, input logic clk_b, input logic d, output logic q);
  logic a_q;
  always_ff @(posedge clk_a) a_q <= d;
  cap u_cap(
`ifdef X
    1'b1,
`else
    ,
`endif
    clk_b, a_q, q);
endmodule
