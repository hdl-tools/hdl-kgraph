// #508: The blank is in the skipped branch: a compile without defines has none.
module cap(input logic clk,
`ifdef X
    input logic en,
`endif
    input logic d, output logic q);
  always_ff @(posedge clk) q <= d;
endmodule
module top(input logic clk_a, input logic clk_b, input logic d, output logic q);
  logic a_q;
  always_ff @(posedge clk_a) a_q <= d;
  cap u_cap(clk_b,
`ifdef X
    ,
`endif
    a_q, q);
endmodule
