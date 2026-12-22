// #367: sync is instantiated inside mid (twice on clk_b, no #180 collapse) and
// inside other (on two clocks, so #180 expands other and sync under it).
module sync(input logic clk, input logic d, output logic q);
  always_ff @(posedge clk) q <= d;
endmodule

module mid(input logic clk, input logic d, output logic q);
  sync u_sync(.clk(clk), .d(d), .q(q));
endmodule

module other(input logic clk, input logic d, output logic q);
  sync u_os(.clk(clk), .d(d), .q(q));
endmodule

module top(
    input logic clk_a, input logic clk_b, input logic d,
    output logic q0, output logic q1, output logic o0, output logic o1);
  logic a0, a1;
  always_ff @(posedge clk_a) a0 <= d;
  always_ff @(posedge clk_a) a1 <= ~d;
  mid   u_top(.clk(clk_b), .d(a0), .q(q0));   // a0: ca -> cb
  mid   u_m  (.clk(clk_b), .d(a1), .q(q1));   // a1: ca -> cb
  other u_o0 (.clk(clk_a), .d(d),  .q(o0));
  other u_o1 (.clk(clk_b), .d(d),  .q(o1));
endmodule
