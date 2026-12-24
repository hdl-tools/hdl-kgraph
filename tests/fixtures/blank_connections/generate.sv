// #508: In a generate block.
module cap(input logic en, input logic clk, input logic d, output logic q);
  always_ff @(posedge clk) q <= d;
endmodule
module top(input logic clk_a, input logic clk_b, input logic d, output logic q);
  logic a_q;
  always_ff @(posedge clk_a) a_q <= d;
  if (1) begin : g
    cap u_cap(, clk_b, a_q, q);
  end
endmodule
