// #369 Case B: 1-bit broadcast input a1 with per-element [1:0] output qa,
// plus equal-width 1-bit output qs (broadcast / multi-driver, stays undecided).
module sync(input logic clk, input logic d, output logic q);
  always_ff @(posedge clk) q <= d;
endmodule

module ssync(input logic clk, input logic d, output logic q);
  always_ff @(posedge clk) q <= d;
endmodule

module top(
    input logic clk_a, input logic clk_b, input logic d,
    output logic [1:0] qa, output logic qs);
  logic a1;
  always_ff @(posedge clk_a) a1 <= d;
  sync u_arr [1:0] (.clk(clk_b), .d(a1), .q(qa));
  ssync u_shared [1:0] (.clk(clk_b), .d(a1), .q(qs));
endmodule
