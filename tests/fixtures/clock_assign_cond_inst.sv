// #198: the SoC's PLL shape. The stub passthrough (a wire module inside
// `gs_stub`) exists only in the `g_stub` branch of a generate; the sibling
// `g_rnm` branch is a real PLL model whose output is NOT its reference.
// Generate conditions are not elaborated, so the stub's copy must not merge
// the PLL output (`pll_clk`, which clocks a flop directly) with `clk_i`.
module gs_wire(input logic i, output logic o);
  assign o = i;
endmodule

module gs_stub(input logic ref_clk_i, output logic out_clk_o);
  gs_wire u_w(.i(ref_clk_i), .o(out_clk_o));
endmodule

module gs_rnm(input logic ref_clk_i, output logic out_clk_o);
  logic osc = 1'b0;
  always_ff @(posedge ref_clk_i) osc <= ~osc;
  assign out_clk_o = osc;
endmodule

module gs_clkgen #(parameter string PLL_IMPL = "STUB") (
    input  logic ref_clk_i,
    output logic out_clk_o
);
  if (PLL_IMPL == "RNM") begin : g_rnm
    gs_rnm u_rnm(.ref_clk_i(ref_clk_i), .out_clk_o(out_clk_o));
  end else begin : g_stub
    gs_stub u_stub(.ref_clk_i(ref_clk_i), .out_clk_o(out_clk_o));
  end
endmodule

module gs_regs(input logic clk, input logic d, output logic q);
  always_ff @(posedge clk) q <= d;
endmodule

module gs_top(input logic clk_i, input logic d, output logic q);
  logic pll_clk, x;
  gs_clkgen u_pll(.ref_clk_i(clk_i), .out_clk_o(pll_clk));
  gs_regs u_ref(.clk(clk_i), .d(d), .q(x));
  gs_regs u_core(.clk(pll_clk), .d(x), .q(q));
endmodule
