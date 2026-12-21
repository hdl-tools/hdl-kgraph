// #354: the MAX_SDC_CHAINS overflow of SdcObjects. mid holds a launching flop
// u_l (clk_a) and a capturing flop u_c (clk_b), so the crossing u_l -> u_c is
// in mid. mid is instantiated twice, as u_a and u_b, on the same clocks, so it
// is analysed once and its flops stand for two instance chains each: with the
// cap lowered below two, an instance object over them is undecided.
module launch(input logic clk, input logic d, output logic q);
  always_ff @(posedge clk) q <= d;
endmodule

module capture(input logic clk, input logic d, output logic q);
  always_ff @(posedge clk) q <= d;
endmodule

module mid(input logic clk_a, input logic clk_b, input logic d, output logic q);
  logic x;
  launch u_l(.clk(clk_a), .d(d), .q(x));
  capture u_c(.clk(clk_b), .d(x), .q(q));
endmodule

module top(input logic clk_a, input logic clk_b, input logic d0, input logic d1,
           output logic q0, output logic q1);
  mid u_a(.clk_a(clk_a), .clk_b(clk_b), .d(d0), .q(q0));
  mid u_b(.clk_a(clk_a), .clk_b(clk_b), .d(d1), .q(q1));
endmodule
