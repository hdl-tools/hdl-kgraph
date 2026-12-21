module top(input logic clk_a, input logic clk_b, input logic clk_c, input logic d, output logic q, output logic q2);
  logic div_clk, a_q, g_q;
  always_ff @(posedge clk_a) div_clk <= ~div_clk;
  always_ff @(posedge clk_a) a_q <= d;
  always_ff @(posedge div_clk) g_q <= d;
  always_ff @(posedge clk_b) q <= a_q;
  always_ff @(posedge clk_b) q2 <= g_q;
endmodule
