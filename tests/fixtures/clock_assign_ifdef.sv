// #198: whole-net copies behind an `ifdef. With no defines both-branches mode
// keeps both arms; only the arm normal evaluation selects (`else here) is
// followed, the other is stamped conditional and never merges a clock.
module ci_regs(input logic clk, input logic d, output logic q);
  always_ff @(posedge clk) q <= d;
endmodule

module ci_top(input logic clk_a, input logic clk_b, input logic d, output logic q);
  logic clk_sel, x;
`ifdef CI_USE_A
  assign clk_sel = clk_a;
`else
  assign clk_sel = clk_b;
`endif
  ci_regs u_a(.clk(clk_a), .d(d), .q(x));
  ci_regs u_s(.clk(clk_sel), .d(x), .q(q));
endmodule
