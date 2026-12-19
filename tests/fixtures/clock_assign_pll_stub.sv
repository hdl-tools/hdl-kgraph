// #198: the stub-PLL shape of a real SoC. The stub passes its reference
// through (`assign out_clk_o = ref_clk_i;`, unconditional), and the parent
// picks the core clock in a generate: a plain assign for the stub, a clock
// mux otherwise. Generate conditions are not elaborated, so the branch assign
// is not followed and the core clock stays apart from its reference — with a
// real PLL the two are asynchronous.
module ps_stub(input logic ref_clk_i, output logic out_clk_o);
  assign out_clk_o = ref_clk_i;
endmodule

module ps_mux(input logic a_i, input logic b_i, input logic sel_i, output logic clk_o);
  assign clk_o = sel_i ? b_i : a_i;
endmodule

module ps_regs(input logic clk, input logic d, output logic q);
  always_ff @(posedge clk) q <= d;
endmodule

module ps_top #(parameter string PLL_IMPL = "STUB") (
    input  logic clk_i,
    input  logic scan_clk_i,
    input  logic scan_mode_i,
    input  logic d,
    output logic q,
    output logic ref_clk_o
);
  logic ref_clk_w, pll_clk_w, core_clk, x;
  assign ref_clk_w = clk_i;
  assign ref_clk_o = ref_clk_w;
  ps_stub u_pll(.ref_clk_i(ref_clk_w), .out_clk_o(pll_clk_w));
  if (PLL_IMPL == "STUB") begin : g_core_clk_stub
    assign core_clk = pll_clk_w;
  end else begin : g_core_clk_pll
    ps_mux u_core_cm(.a_i(pll_clk_w), .b_i(scan_clk_i), .sel_i(scan_mode_i), .clk_o(core_clk));
  end
  ps_regs u_ref(.clk(ref_clk_w), .d(d), .q(x));
  ps_regs u_core(.clk(core_clk), .d(x), .q(q));
endmodule
