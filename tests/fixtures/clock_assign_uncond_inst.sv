// #198 positive control for clock_assign_cond_inst.sv: the same passthrough,
// instantiated unconditionally, is followed — one domain, no crossing.
module gu_wire(input logic i, output logic o);
  assign o = i;
endmodule

module gu_stub(input logic ref_clk_i, output logic out_clk_o);
  gu_wire u_w(.i(ref_clk_i), .o(out_clk_o));
endmodule

module gu_regs(input logic clk, input logic d, output logic q);
  always_ff @(posedge clk) q <= d;
endmodule

module gu_top(input logic clk_i, input logic d, output logic q);
  logic pll_clk, x;
  gu_stub u_stub(.ref_clk_i(clk_i), .out_clk_o(pll_clk));
  gu_regs u_ref(.clk(clk_i), .d(d), .q(x));
  gu_regs u_core(.clk(pll_clk), .d(x), .q(q));
endmodule
