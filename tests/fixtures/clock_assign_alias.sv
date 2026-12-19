// #198: a clock copied by a plain continuous assign is the same net. Both
// registers run on the clock of `top`; `sub` forwards it through a buffer
// module and `assign ref_o = w;`. One domain, no CDC suspect.
module ca_buf(input logic i, output logic o);
  assign o = i;
endmodule

module ca_regs(input logic clk, input logic d, output logic q);
  always_ff @(posedge clk) q <= d;
endmodule

module ca_sub(input logic clk_i, input logic d, output logic q, output logic ref_o);
  logic w;
  ca_buf u_b(.i(clk_i), .o(w));
  assign ref_o = w;
  ca_regs u_r(.clk(w), .d(d), .q(q));
endmodule

module ca_top(input logic clk, input logic d, output logic q);
  logic rc, x;
  ca_sub  u_p(.clk_i(clk), .d(d), .q(x), .ref_o(rc));
  ca_regs u_t(.clk(rc), .d(x), .q(q));
endmodule
