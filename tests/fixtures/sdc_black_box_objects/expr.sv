// #282: a black-box pin bound to an expression names no whole net.
module top(input logic clk_a, input logic clk_b, input logic d, output logic q);
  logic [1:0] sel;
  logic gclk, a_q;
  bbcell u_bb(.A(d), .Y(sel[0]));
  assign gclk = sel[0] ? clk_b : clk_a;
  always_ff @(posedge clk_a) a_q <= d;
  always_ff @(posedge gclk) q <= a_q;
endmodule
