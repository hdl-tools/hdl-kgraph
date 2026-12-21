// #327: the reset r_q, launched on clk_a, reaches the reset of q (on clk_b)
// through the combinational nets r_m1 and r_m.
module rdtop(input logic clk_a, clk_b, d, e, output logic q);
  logic r_q, r_m1, r_m;
  always_ff @(posedge clk_a) r_q <= d;
  assign r_m1 = ~r_q;
  assign r_m = r_m1 & e;
  always_ff @(posedge clk_b or posedge r_m) if (r_m) q <= 1'b0; else q <= d;
endmodule
