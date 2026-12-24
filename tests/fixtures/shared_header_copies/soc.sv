module soc(input logic clk_a, input logic clk_b, input logic d, output logic q);
  core u_core (.clk_a(clk_a), .clk_b(clk_b), .d(d), .q(q));
endmodule
