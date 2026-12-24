module top(input logic clk_a, input logic clk_b, input logic i [7:0], output logic o [7:0]);
  logic a_q [7:0];
  always_ff @(posedge clk_a) a_q <= i;
  sync u_sync(.clk(clk_b), .d(a_q), .q(o));
endmodule
