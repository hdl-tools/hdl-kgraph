// #198 with #180: a clock buffer written as an assign, instantiated on two
// different clocks. The assign joins the buffer's ports in each instance
// only, so `a` and `b` stay separate and the crossing between them is kept.
module cm_buf(input logic i, output logic o);
  assign o = i;
endmodule

module cm_regs(input logic clk, input logic d, output logic q);
  always_ff @(posedge clk) q <= d;
endmodule

module cm_top(input logic a, input logic b, input logic d, output logic q);
  logic ca, cb, x;
  cm_buf  u_ba(.i(a), .o(ca));
  cm_buf  u_bb(.i(b), .o(cb));
  cm_regs u_ra(.clk(ca), .d(d), .q(x));
  cm_regs u_rb(.clk(cb), .d(x), .q(q));
endmodule
